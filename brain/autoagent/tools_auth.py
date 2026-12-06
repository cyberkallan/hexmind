"""Phase-2 auth/session tools: jwt analyzer, cookie auditor, basic bruteforcer."""

import base64
import hashlib
import hmac
import json
import ssl
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from .logger import get_logger
from .tool_base import Tool, register

log = get_logger("tools.auth")
UA = "Mozilla/5.0 (HexMind)"


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode())


# ── jwt_analyze ──────────────────────────────────────────────────────────────
_WEAK_SECRETS = ["secret", "password", "123456", "admin", "changeme", "jwt",
                 "hmac", "secretkey", "default", "test", "qwerty"]


def _hmac_verify(alg: str, signing_input: bytes, sig: bytes, key: bytes) -> bool:
    mapping = {"HS256": hashlib.sha256, "HS384": hashlib.sha384, "HS512": hashlib.sha512}
    h = mapping.get(alg)
    if not h:
        return False
    return hmac.compare_digest(hmac.new(key, signing_input, h).digest(), sig)


def jwt_analyze(token: str, wordlist: list = None, timeout: int = 2) -> dict:
    """Decode a JWT; report none-alg, weak secret, alg confusion, expiry."""
    parts = token.strip().split(".")
    if len(parts) != 3:
        return {"ok": False, "error": "not a 3-part JWT"}
    h_b64, p_b64, s_b64 = parts
    try:
        header = json.loads(_b64url_decode(h_b64))
        payload = json.loads(_b64url_decode(p_b64))
    except Exception as e:
        return {"ok": False, "error": f"decode failed: {e}"}
    try:
        sig = _b64url_decode(s_b64) if s_b64 else b""
    except Exception:
        sig = b""

    alg = header.get("alg", "")
    issues = []

    if alg.lower() == "none":
        issues.append("alg=none — unsigned token accepted")
    if header.get("typ", "").lower() == "jwt" and not sig:
        issues.append("signature empty")

    now = int(time.time())
    exp = payload.get("exp")
    if exp and int(exp) < now:
        issues.append(f"token expired {now - int(exp)}s ago")
    nbf = payload.get("nbf")
    if nbf and int(nbf) > now:
        issues.append(f"token not yet valid (nbf in {int(nbf) - now}s)")

    cracked = None
    if alg.upper() in ("HS256", "HS384", "HS512") and sig:
        signing_input = f"{h_b64}.{p_b64}".encode()
        candidates = list(dict.fromkeys((wordlist or []) + _WEAK_SECRETS))
        t_end = time.time() + timeout
        for sec in candidates:
            if time.time() > t_end:
                break
            if _hmac_verify(alg.upper(), signing_input, sig, sec.encode()):
                cracked = sec
                issues.append(f"weak HMAC secret: {sec!r}")
                break

    if header.get("kid"):
        issues.append("kid header present — check for path traversal / SQLi sinks")
    if header.get("jku") or header.get("jwk"):
        issues.append("jku/jwk header — test attacker-controlled key URL")

    return {
        "ok": True, "header": header, "payload": payload,
        "alg": alg, "signature_present": bool(sig),
        "weak_secret": cracked, "issues": issues,
    }


register(Tool(
    name="jwt_analyze",
    description="Decode + audit a JWT (alg=none, weak HMAC, exp, kid/jku sinks).",
    parameters={
        "type": "object",
        "properties": {
            "token": {"type": "string"},
            "wordlist": {"type": "array", "items": {"type": "string"}},
            "timeout": {"type": "integer", "default": 2},
        },
        "required": ["token"],
    },
    run=jwt_analyze,
    tags=["auth", "jwt"],
))


# ── cookie_audit ────────────────────────────────────────────────────────────
def cookie_audit(url: str, timeout: int = 10) -> dict:
    """Fetch a URL and audit Set-Cookie headers for Secure/HttpOnly/SameSite."""
    from .findings import finding, tool_result
    if "://" not in url:
        url = "http://" + url
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    ctx = ssl._create_unverified_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            raw_cookies = r.headers.get_all("Set-Cookie") or []
            status = r.status
    except urllib.error.HTTPError as e:
        raw_cookies = (e.headers.get_all("Set-Cookie") if e.headers else []) or []
        status = e.code
    except Exception as e:
        return {"ok": False, "error": str(e)}

    cookies = []
    findings = []
    for raw in raw_cookies:
        attrs = [a.strip() for a in raw.split(";")]
        name = attrs[0].split("=", 1)[0] if attrs else ""
        flags = {a.lower().split("=", 1)[0] for a in attrs[1:]}
        missing = []
        if "secure" not in flags: missing.append("Secure")
        if "httponly" not in flags: missing.append("HttpOnly")
        if "samesite" not in flags: missing.append("SameSite")
        same = next((a.split("=", 1)[1] for a in attrs[1:] if a.lower().startswith("samesite=")), "")
        is_session_name = any(tok in name.lower() for tok in ("session", "sid", "auth", "token", "jwt", "login"))

        if "SameSite=None requires Secure" not in missing and same.lower() == "none" and "secure" not in flags:
            missing.append("SameSite=None requires Secure")
            findings.append(finding(
                severity="high", cwe="CWE-1275",
                title=f"cookie {name}: SameSite=None without Secure",
                evidence=raw, target=url,
                fix="add Secure when SameSite=None; browsers reject otherwise",
                details={"cookie": name},
            ))
        for flag in missing:
            if flag == "SameSite=None requires Secure":
                continue
            sev = ("high" if is_session_name and flag in ("Secure", "HttpOnly")
                   else "medium" if is_session_name else "low")
            findings.append(finding(
                severity=sev, cwe="CWE-1004" if flag == "HttpOnly" else "CWE-614",
                title=f"cookie {name}: missing {flag}",
                evidence=raw, target=url,
                fix=f"add {flag} attribute",
                details={"cookie": name, "flag": flag},
            ))

        cookies.append({"name": name, "raw": raw, "missing": missing, "samesite": same or None})

    return tool_result("cookie_audit", url, findings, status=status, cookies=cookies)


register(Tool(
    name="cookie_audit",
    description="Audit Set-Cookie flags on a URL (Secure, HttpOnly, SameSite).",
    parameters={
        "type": "object",
        "properties": {"url": {"type": "string"}, "timeout": {"type": "integer", "default": 10}},
        "required": ["url"],
    },
    run=cookie_audit,
    tags=["auth", "cookies"],
))


# ── http_bruteforce ─────────────────────────────────────────────────────────
def _login_attempt(url: str, user: str, pwd: str, user_field: str, pass_field: str,
                   extra: dict, success_regex: str, failure_regex: str, timeout: int) -> dict:
    data = {user_field: user, pass_field: pwd, **(extra or {})}
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"User-Agent": UA,
                                          "Content-Type": "application/x-www-form-urlencoded"})
    ctx = ssl._create_unverified_context()
    import re
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            text = r.read(100_000).decode("utf-8", errors="ignore")
            status = r.status
    except urllib.error.HTTPError as e:
        try: text = e.read().decode("utf-8", errors="ignore")
        except Exception: text = ""
        status = e.code
    except Exception as e:
        return {"user": user, "password": pwd, "error": str(e)}
    hit = False
    if success_regex:
        hit = bool(re.search(success_regex, text, re.I))
    elif failure_regex:
        hit = not re.search(failure_regex, text, re.I)
    else:
        hit = status in (302, 303) or "logout" in text.lower()
    return {"user": user, "password": pwd, "status": status, "hit": hit}


def http_bruteforce(url: str, users: list, passwords: list,
                    user_field: str = "username", pass_field: str = "password",
                    extra: dict = None, success_regex: str = "",
                    failure_regex: str = "invalid|incorrect|try again",
                    rate_per_sec: float = 2.0, workers: int = 4,
                    timeout: int = 10, max_attempts: int = 500,
                    confirm_authorized: bool = False) -> dict:
    """Rate-limited HTTP form brute-forcer. Requires confirm_authorized=True."""
    if not confirm_authorized:
        return {"ok": False, "error": "refused: pass confirm_authorized=true (authorized test only)"}
    attempts = [(u, p) for u in users for p in passwords][:max_attempts]
    found = []
    delay = 1.0 / max(rate_per_sec, 0.1)
    start = time.perf_counter()
    done = 0

    def pacer():
        nonlocal done
        done += 1
        target = start + done * delay
        slack = target - time.perf_counter()
        if slack > 0:
            time.sleep(slack)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {}
        for u, p in attempts:
            pacer()
            futs[ex.submit(_login_attempt, url, u, p, user_field, pass_field,
                           extra, success_regex, failure_regex, timeout)] = (u, p)
        for f in as_completed(futs):
            r = f.result()
            if r.get("hit"):
                found.append({"user": r["user"], "password": r["password"], "status": r.get("status")})
    return {"ok": True, "tried": len(attempts), "found": found}


register(Tool(
    name="http_bruteforce",
    description="Rate-limited HTTP login brute-forcer. Requires confirm_authorized.",
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "users": {"type": "array", "items": {"type": "string"}},
            "passwords": {"type": "array", "items": {"type": "string"}},
            "user_field": {"type": "string", "default": "username"},
            "pass_field": {"type": "string", "default": "password"},
            "extra": {"type": "object"},
            "success_regex": {"type": "string"},
            "failure_regex": {"type": "string", "default": "invalid|incorrect|try again"},
            "rate_per_sec": {"type": "number", "default": 2.0},
            "workers": {"type": "integer", "default": 4},
            "timeout": {"type": "integer", "default": 10},
            "max_attempts": {"type": "integer", "default": 500},
            "confirm_authorized": {"type": "boolean", "default": False},
        },
        "required": ["url", "users", "passwords"],
    },
    run=http_bruteforce,
    dangerous=True,
    tags=["auth", "brute"],
))
