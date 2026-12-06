"""
Follow-up rules — after a tool returns, inspect its result and tell the agent
what the strongest next move is. The suggestions are *appended* to the tool's
output so the model sees them in the same JSON blob it just read.

Rules are plain python — add one by adding a function with the tool's name to
_RULES. Each rule gets (result, session) and returns a list of suggestion
dicts: {"tool": <name>, "args": {...}, "why": "...", "severity_signal": ...}
"""

from typing import Any, Callable, Dict, List
from urllib.parse import urlparse

from .logger import get_logger
from .session import current as current_session

log = get_logger("followup")

_SEV_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


def _has_findings(result: Dict[str, Any], min_sev: str = "medium") -> bool:
    findings = result.get("findings") or []
    cutoff = _SEV_RANK.get(min_sev, 2)
    return any(_SEV_RANK.get(f.get("severity", "info"), 0) >= cutoff for f in findings)


# ── rules keyed by tool name ────────────────────────────────────────────────
def _after_port_scan(result, s) -> List[Dict[str, Any]]:
    out = []
    if not result.get("ok"):
        return out
    host = result.get("host") or result.get("ip")
    s.add_open_ports(host or "", result.get("open") or [])
    for p in result.get("open") or []:
        port, svc = p.get("port"), (p.get("service") or "").lower()
        if port in (80, 8080, 8000):
            out.append({"tool": "http_probe", "args": {"url": f"http://{host}:{port}/"},
                        "why": f"port {port} open ({svc}); fingerprint tech + discover paths"})
        elif port in (443, 8443):
            out.append({"tool": "http_probe", "args": {"url": f"https://{host}:{port}/"},
                        "why": f"port {port} TLS open ({svc})"})
    return out


def _after_subdomain_enum(result, s) -> List[Dict[str, Any]]:
    subs = result.get("subdomains") or []
    for sub in subs[:50]:
        s.add_subdomain(sub)
    picks = subs[:3]
    return [{"tool": "http_probe", "args": {"url": f"http://{sub}/"},
             "why": f"live-probe subdomain {sub}"} for sub in picks]


def _after_http_probe(result, s) -> List[Dict[str, Any]]:
    if not result.get("ok"):
        return []
    url = result.get("url", "")
    s.add_endpoint(url)
    out = []
    tech = [t.lower() for t in result.get("technologies") or []]
    if "wordpress" in tech:
        out.append({"tool": "dir_discover", "args": {"url": url,
                    "wordlist": ["wp-admin", "wp-login.php", "wp-content/debug.log",
                                 "xmlrpc.php", "wp-json/wp/v2/users"]},
                    "why": "WordPress fingerprint — enumerate wp-specific endpoints"})
    if any(t in tech for t in ("php", "laravel")):
        out.append({"tool": "lfi_test", "args": {"url": f"{url}?file=index", "param": "file"},
                    "why": "PHP stack — test for LFI on common `file` parameter"})
    if "drupal" in tech or "joomla" in tech:
        out.append({"tool": "dir_discover", "args": {"url": url,
                    "wordlist": ["administrator", "CHANGELOG.txt", "README.txt", "CHANGELOG",
                                 "core/CHANGELOG.txt", "install.php"]},
                    "why": "CMS fingerprint — version disclosure endpoints"})
    # Always worth probing cookies + params on any reachable origin
    out.append({"tool": "cookie_audit", "args": {"url": url},
                "why": "audit Set-Cookie flags on probed origin"})
    out.append({"tool": "param_discover", "args": {"url": url},
                "why": "discover reflected query parameters"})
    return out


def _after_param_discover(result, s) -> List[Dict[str, Any]]:
    out = []
    base = result.get("target", "")
    for f in result.get("findings") or []:
        pname = (f.get("details") or {}).get("param") or ""
        if not pname:
            continue
        s.add_param(pname)
        # xss + sqli on every reflected parameter
        url = f.get("target") or base
        out.append({"tool": "xss_test",  "args": {"url": url, "param": pname},
                    "why": f"reflected parameter `{pname}` — verify XSS context"})
        out.append({"tool": "sqli_test", "args": {"url": url, "param": pname},
                    "why": f"reflected parameter `{pname}` — probe for SQLi"})
        # Classic sink names open other doors
        low = pname.lower()
        if low in ("file", "path", "page", "include", "doc", "template"):
            out.append({"tool": "lfi_test", "args": {"url": url, "param": pname},
                        "why": f"param `{pname}` name suggests file-include sink"})
        if low in ("url", "uri", "next", "redirect", "return", "callback", "continue", "ref"):
            out.append({"tool": "open_redirect_test", "args": {"url": url, "param": pname},
                        "why": f"param `{pname}` name suggests redirect/SSRF sink"})
            out.append({"tool": "ssrf_probe", "args": {"url": url, "param": pname},
                        "why": f"param `{pname}` name suggests SSRF sink"})
    return out[:10]  # cap so the agent isn't flooded


def _after_dir_discover(result, s) -> List[Dict[str, Any]]:
    out = []
    for hit in (result.get("hits") or [])[:20]:
        s.add_endpoint(hit.get("url", ""))
    # 401/403 hits are worth revisiting with auth or param fuzzing
    for h in result.get("hits") or []:
        if h.get("status") in (401, 403):
            out.append({"tool": "http_probe", "args": {"url": h["url"]},
                        "why": f"{h['status']} on {h['url']} — fingerprint auth layer"})
    return out[:5]


def _after_cookie_audit(result, s) -> List[Dict[str, Any]]:
    # If any session cookie value looks like a JWT, analyze it.
    out = []
    import re
    jwt_re = re.compile(r"\beyJ[A-Za-z0-9_\-]+\.eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*")
    for c in result.get("cookies") or []:
        m = jwt_re.search(c.get("raw", ""))
        if m:
            out.append({"tool": "jwt_analyze", "args": {"token": m.group(0)},
                        "why": f"cookie {c.get('name')!r} contains a JWT — audit it"})
    return out


def _after_xss_test(result, s) -> List[Dict[str, Any]]:
    # If every payload encoded, suggest encoding variants via payload_encode
    findings = result.get("findings") or []
    all_encoded = findings and all(f.get("severity") == "low" for f in findings)
    if all_encoded:
        return [{"tool": "payload_encode",
                 "args": {"data": "<svg/onload=alert(1)>",
                          "encodings": ["unicode", "html_num", "html_hex", "url_double"]},
                 "why": "payload HTML-encoded — generate encoding variants to try"}]
    return []


def _after_sqli_test(result, s) -> List[Dict[str, Any]]:
    # Boolean-only hit → suggest UNION/time via different time_threshold
    findings = result.get("findings") or []
    if findings and all("boolean" in f.get("title", "").lower() for f in findings):
        return [{"tool": "sqli_test",
                 "args": {"url": result.get("target", ""),
                          "param": result.get("param", ""),
                          "time_threshold_ms": 2500},
                 "why": "boolean-based only — retry with lower time threshold to confirm time-based"}]
    return []


def _after_ssrf_probe(result, s) -> List[Dict[str, Any]]:
    # critical → generate a reverse-shell for next step; tells agent cloud creds likely reachable
    if _has_findings(result, "critical"):
        return [{"tool": "revshell_gen", "args": {"host": "YOUR_LISTENER_IP", "port": 4444},
                 "why": "metadata reached — if RCE follows, prep reverse-shell payloads"}]
    return []


def _after_cors_check(result, s) -> List[Dict[str, Any]]:
    # critical CORS → request_discover plus host header follow-up
    if _has_findings(result, "high"):
        base = result.get("target") or ""
        return [{"tool": "host_header_test", "args": {"url": base},
                 "why": "CORS trust is loose — check for host-header injection too"}]
    return []


def _after_secret_scan(result, s) -> List[Dict[str, Any]]:
    # If an AWS key leaked, note it in session. No automatic action — rotate is human-only.
    for f in result.get("findings") or []:
        if "aws_access_key" in f.get("title", ""):
            s.notes.append(f"AWS key observed: {f.get('evidence')}")
    return []


_RULES: Dict[str, Callable[[Dict[str, Any], Any], List[Dict[str, Any]]]] = {
    "port_scan":          _after_port_scan,
    "subdomain_enum":     _after_subdomain_enum,
    "http_probe":         _after_http_probe,
    "param_discover":     _after_param_discover,
    "dir_discover":       _after_dir_discover,
    "cookie_audit":       _after_cookie_audit,
    "xss_test":           _after_xss_test,
    "sqli_test":          _after_sqli_test,
    "ssrf_probe":         _after_ssrf_probe,
    "cors_check":         _after_cors_check,
    "secret_scan":        _after_secret_scan,
}


def enrich(tool_name: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """Mutate+return the result with `next_steps` + feed session state."""
    s = current_session()
    # Always record any findings the tool produced
    if isinstance(result, dict) and "findings" in result:
        s.add_findings(tool_name, result.get("findings") or [])
    rule = _RULES.get(tool_name)
    if not rule:
        return result
    try:
        steps = rule(result, s) or []
    except Exception as e:
        log.exception("followup rule failed for %s", tool_name)
        steps = [{"error": f"followup rule failed: {e}"}]
    if steps:
        result["next_steps"] = steps
        log.info("followup: %s → %d suggestion(s)", tool_name, len(steps))
    return result
