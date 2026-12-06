"""Phase-2 utility tools: real encoder/mutator, hash identifier, secret scanner,
and the sandboxed shell wrapper that is the agent's one allowed shell entrypoint."""

import base64
import binascii
import hashlib
import html
import os
import re
import urllib.parse
from pathlib import Path

from .logger import get_logger
from .sandbox import Sandbox
from .tool_base import Tool, register

log = get_logger("tools.util")

# One sandbox per process is fine for the agent.
_SB = Sandbox(session_name="agent", yolo=False)


# ── shell_run (the ONE allowed shell entrypoint) ────────────────────────────
def shell_run(cmd: str, timeout: int = 30) -> dict:
    """Run a command in the sandboxed workspace. Confirms dangerous patterns."""
    return _SB.run(cmd, timeout=timeout)


register(Tool(
    name="shell_run",
    description="Run a shell command inside the sandboxed workspace (cwd pinned).",
    parameters={
        "type": "object",
        "properties": {"cmd": {"type": "string"}, "timeout": {"type": "integer", "default": 30}},
        "required": ["cmd"],
    },
    run=shell_run,
    dangerous=True,
    tags=["util", "shell"],
))


# ── payload_encode ──────────────────────────────────────────────────────────
def payload_encode(data: str, encodings: list = None) -> dict:
    """Real multi-encoding transformer. No LLM. Variants = compositions."""
    encodings = encodings or ["url", "url_double", "b64", "hex", "html", "unicode",
                              "mysql_comment", "mysql_ws", "case_random", "null_byte"]
    out = {}
    b = data.encode()
    out["original"] = data

    for enc in encodings:
        try:
            if enc == "url":
                out["url"] = urllib.parse.quote(data, safe="")
            elif enc == "url_double":
                out["url_double"] = urllib.parse.quote(urllib.parse.quote(data, safe=""), safe="")
            elif enc == "url_plus":
                out["url_plus"] = urllib.parse.quote_plus(data)
            elif enc == "b64":
                out["b64"] = base64.b64encode(b).decode()
            elif enc == "b64_url":
                out["b64_url"] = base64.urlsafe_b64encode(b).decode().rstrip("=")
            elif enc == "hex":
                out["hex"] = binascii.hexlify(b).decode()
            elif enc == "hex_0x":
                out["hex_0x"] = "0x" + binascii.hexlify(b).decode()
            elif enc == "html":
                out["html"] = html.escape(data)
            elif enc == "html_num":
                out["html_num"] = "".join(f"&#{ord(c)};" for c in data)
            elif enc == "html_hex":
                out["html_hex"] = "".join(f"&#x{ord(c):x};" for c in data)
            elif enc == "unicode":
                out["unicode"] = "".join(f"\\u{ord(c):04x}" for c in data)
            elif enc == "mysql_comment":
                out["mysql_comment"] = data.replace(" ", "/**/")
            elif enc == "mysql_ws":
                out["mysql_ws"] = data.replace(" ", "%09")
            elif enc == "case_random":
                import random
                out["case_random"] = "".join(c.upper() if random.random() > .5 else c.lower() for c in data)
            elif enc == "null_byte":
                out["null_byte"] = data + "%00"
            elif enc == "utf7":
                out["utf7"] = data.encode("utf-7").decode()
        except Exception as e:
            out[enc + "_error"] = str(e)
    return {"ok": True, "encodings": out}


register(Tool(
    name="payload_encode",
    description="Encode a payload in URL/b64/hex/html/unicode/MySQL-whitespace variants.",
    parameters={
        "type": "object",
        "properties": {
            "data": {"type": "string"},
            "encodings": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["data"],
    },
    run=payload_encode,
    tags=["util", "encoding"],
))


# ── hash_identify ───────────────────────────────────────────────────────────
_HASH_PATTERNS = [
    (re.compile(r"^[a-f0-9]{32}$", re.I),            ["MD5", "NTLM", "LM half"]),
    (re.compile(r"^[a-f0-9]{40}$", re.I),            ["SHA-1", "MySQL5 (41 w/ *)"]),
    (re.compile(r"^\*[A-F0-9]{40}$"),                ["MySQL 4.1+"]),
    (re.compile(r"^[a-f0-9]{56}$", re.I),            ["SHA-224"]),
    (re.compile(r"^[a-f0-9]{64}$", re.I),            ["SHA-256", "Keccak-256"]),
    (re.compile(r"^[a-f0-9]{96}$", re.I),            ["SHA-384"]),
    (re.compile(r"^[a-f0-9]{128}$", re.I),           ["SHA-512", "Whirlpool"]),
    (re.compile(r"^\$2[aby]\$\d{2}\$"),              ["bcrypt"]),
    (re.compile(r"^\$1\$"),                           ["md5crypt"]),
    (re.compile(r"^\$5\$"),                           ["SHA-256 crypt"]),
    (re.compile(r"^\$6\$"),                           ["SHA-512 crypt"]),
    (re.compile(r"^\$y\$|^\$7\$"),                    ["yescrypt / scrypt"]),
    (re.compile(r"^\$argon2id?\$"),                   ["Argon2"]),
    (re.compile(r"^\$pbkdf2"),                        ["PBKDF2"]),
    (re.compile(r"^[A-Za-z0-9./]{13}$"),              ["DES crypt"]),
    (re.compile(r"^[A-Za-z0-9+/]{27}=$"),             ["base64 (unknown)"]),
    (re.compile(r"^[0-9a-f]{16}$", re.I),             ["MySQL3.23 / CRC64"]),
]
_HASHCAT_MODES = {
    "MD5": 0, "SHA-1": 100, "SHA-256": 1400, "SHA-512": 1700,
    "NTLM": 1000, "MySQL 4.1+": 300, "bcrypt": 3200,
    "md5crypt": 500, "SHA-512 crypt": 1800, "Argon2": 13700,
    "DES crypt": 1500, "SHA-224": 1300,
}


def hash_identify(value: str) -> dict:
    """Identify likely hash algorithm(s) and corresponding hashcat modes."""
    value = value.strip()
    candidates = []
    for pat, names in _HASH_PATTERNS:
        if pat.match(value):
            for n in names:
                candidates.append({"algorithm": n, "hashcat_mode": _HASHCAT_MODES.get(n)})
    return {"ok": True, "value_len": len(value), "candidates": candidates}


register(Tool(
    name="hash_identify",
    description="Identify likely hash algorithm and hashcat mode for a string.",
    parameters={
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
    },
    run=hash_identify,
    tags=["util", "hash"],
))


# ── hash_crack (interface to hashcat / john if installed) ───────────────────
def hash_crack(hash_value: str, wordlist: str, mode: int, tool: str = "auto",
               timeout: int = 60) -> dict:
    """Thin wrapper that invokes hashcat or john. Does not install them."""
    import shutil
    sb = Sandbox(session_name="crack", yolo=True)
    hash_path = sb.path("hash.txt")
    hash_path.write_text(hash_value + "\n")

    use = tool
    if tool == "auto":
        if shutil.which("hashcat"): use = "hashcat"
        elif shutil.which("john"):  use = "john"
        else: return {"ok": False, "error": "install hashcat or john first"}

    if use == "hashcat":
        cmd = f"hashcat -m {mode} -a 0 --quiet --potfile-disable {hash_path} {wordlist}"
    else:
        cmd = f"john --wordlist={wordlist} --format=raw-md5 {hash_path}"
    r = sb.run(cmd, timeout=timeout)
    return {"ok": r["ok"], "tool": use, "stdout": r["stdout"], "stderr": r["stderr"], "exit": r["exit"]}


register(Tool(
    name="hash_crack",
    description="Invoke hashcat/john against a hash with a given wordlist.",
    parameters={
        "type": "object",
        "properties": {
            "hash_value": {"type": "string"}, "wordlist": {"type": "string"},
            "mode": {"type": "integer"}, "tool": {"type": "string", "default": "auto"},
            "timeout": {"type": "integer", "default": 60},
        },
        "required": ["hash_value", "wordlist", "mode"],
    },
    run=hash_crack,
    tags=["util", "hash", "crack"],
))


# ── secret_scan ─────────────────────────────────────────────────────────────
#   rule name,  severity,  regex
_SECRET_RULES = [
    ("aws_access_key",   "critical", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("aws_secret",       "critical", re.compile(r"(?i)aws(.{0,20})?(secret|private).{0,20}['\"][0-9a-zA-Z/+=]{40}['\"]")),
    ("gcp_service_acc",  "critical", re.compile(r"\"type\":\s*\"service_account\"")),
    ("google_api_key",   "high",     re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("slack_token",      "high",     re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("slack_webhook",    "medium",   re.compile(r"https://hooks\.slack\.com/services/[A-Z0-9/]+")),
    ("github_pat",       "critical", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
    ("github_fine_pat",  "critical", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{70,}\b")),
    ("github_oauth",     "high",     re.compile(r"\bgho_[A-Za-z0-9]{36}\b")),
    ("stripe_live",      "critical", re.compile(r"\bsk_live_[A-Za-z0-9]{24,}\b")),
    ("stripe_publishable","low",     re.compile(r"\bpk_live_[A-Za-z0-9]{24,}\b")),
    ("heroku_key",       "high",     re.compile(r"\b[hH]eroku.{0,30}[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")),
    ("private_key_pem",  "critical", re.compile(r"-----BEGIN (RSA|DSA|EC|OPENSSH|PGP) PRIVATE KEY-----")),
    ("jwt_token",        "medium",   re.compile(r"\beyJ[A-Za-z0-9_\-]+\.eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+")),
    ("bearer_token",     "medium",   re.compile(r"(?i)bearer\s+[A-Za-z0-9\-_\.=]{20,}")),
    ("hardcoded_password","medium",  re.compile(r"(?i)(password|passwd|pwd)\s*[:=]\s*['\"][^'\"]{6,}['\"]")),
    ("mongo_uri_with_creds","high",  re.compile(r"\bmongodb(?:\+srv)?://[^:/\s'\"]+:[^@\s'\"]+@")),
    ("postgres_uri_with_creds","high",re.compile(r"\bpostgres(?:ql)?://[^:/\s'\"]+:[^@\s'\"]+@")),
]


def _scan_text(text: str, source: str) -> list:
    from .findings import finding
    hits = []
    for name, sev, pat in _SECRET_RULES:
        for m in pat.finditer(text):
            s = m.group(0)
            if len(s) > 180:
                s = s[:180] + "..."
            hits.append(finding(
                severity=sev, cwe="CWE-798",
                title=f"secret leaked: {name}",
                evidence=s, target=source,
                fix="rotate the credential immediately, move to secrets manager / env, scrub history",
                details={"rule": name},
            ))
    return hits


def secret_scan(path: str = "", text: str = "", max_files: int = 500,
                max_bytes: int = 1_000_000) -> dict:
    """Scan a file/dir or a raw string for exposed secrets."""
    from .findings import tool_result
    findings = []
    if text:
        findings += _scan_text(text, "<text>")
    scanned = 0
    if path:
        p = Path(os.path.expanduser(path))
        if not p.exists():
            return {"ok": False, "error": f"path not found: {p}"}
        files = []
        if p.is_file():
            files = [p]
        else:
            for f in p.rglob("*"):
                if len(files) >= max_files: break
                if f.is_file() and f.stat().st_size <= max_bytes:
                    skip = any(seg in f.parts for seg in (".git", "node_modules", "__pycache__", ".venv", "venv"))
                    if not skip:
                        files.append(f)
        for f in files:
            try:
                data = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            scanned += 1
            findings += _scan_text(data, str(f))
    return tool_result("secret_scan", path or "<text>", findings, scanned_files=scanned)


register(Tool(
    name="secret_scan",
    description="Scan a file/directory or raw text for leaked API keys & secrets.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"}, "text": {"type": "string"},
            "max_files": {"type": "integer", "default": 500},
            "max_bytes": {"type": "integer", "default": 1000000},
        },
    },
    run=secret_scan,
    tags=["util", "secrets"],
))
