"""Phase-2 recon tools: port scan, subdomains, http probe, dir fuzz."""

import json
import re
import shutil
import socket
import ssl
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from .logger import get_logger
from .sandbox import Sandbox
from .tool_base import Tool, register

log = get_logger("tools.recon")

UA = "Mozilla/5.0 (HexMind)"


# ── port_scan ────────────────────────────────────────────────────────────────
def _grab_banner(host: str, port: int, timeout: float) -> str:
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            try:
                return s.recv(128).decode("utf-8", errors="ignore").strip()
            except Exception:
                return ""
    except Exception:
        return ""


def _port_check(host: str, port: int, timeout: float):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        if s.connect_ex((host, port)) == 0:
            try:
                svc = socket.getservbyport(port)
            except Exception:
                svc = "?"
            banner = _grab_banner(host, port, timeout)
            return {"port": port, "service": svc, "banner": banner}
    except Exception:
        return None
    finally:
        s.close()
    return None


def port_scan(host: str, ports: str = "1-1024", timeout: float = 0.5, workers: int = 200) -> dict:
    """TCP connect scan with banner grab."""
    plist = []
    for part in ports.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            plist.extend(range(int(a), int(b) + 1))
        elif part:
            plist.append(int(part))
    plist = sorted(set(p for p in plist if 1 <= p <= 65535))

    try:
        ip = socket.gethostbyname(host)
    except Exception as e:
        return {"ok": False, "error": f"dns: {e}"}

    open_ports = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_port_check, ip, p, timeout) for p in plist]
        for f in as_completed(futs):
            r = f.result()
            if r:
                open_ports.append(r)
    open_ports.sort(key=lambda x: x["port"])
    return {"ok": True, "host": host, "ip": ip, "scanned": len(plist), "open": open_ports}


register(Tool(
    name="port_scan",
    description="Scan TCP ports on a host with service + banner detection.",
    parameters={
        "type": "object",
        "properties": {
            "host":    {"type": "string", "description": "hostname or IP"},
            "ports":   {"type": "string", "description": "e.g. '22,80,443' or '1-1024'", "default": "1-1024"},
            "timeout": {"type": "number", "default": 0.5},
            "workers": {"type": "integer", "default": 200},
        },
        "required": ["host"],
    },
    run=port_scan,
    tags=["recon"],
))


# ── subdomains ──────────────────────────────────────────────────────────────
def subdomain_enum(domain: str, use_subfinder: bool = True) -> dict:
    """Pull subdomains from crt.sh (+ subfinder if installed)."""
    found: set = set()

    try:
        url = f"https://crt.sh/?q=%25.{urllib.parse.quote(domain)}&output=json"
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8", errors="ignore") or "[]")
        for row in data:
            for name in str(row.get("name_value", "")).splitlines():
                name = name.strip().lstrip("*.")
                if name.endswith(domain):
                    found.add(name.lower())
    except Exception as e:
        log.warning("crt.sh failed: %s", e)

    if use_subfinder and shutil.which("subfinder"):
        r = Sandbox("recon", yolo=True).run(f"subfinder -silent -d {domain}", timeout=60)
        for line in r["stdout"].splitlines():
            line = line.strip().lower()
            if line.endswith(domain):
                found.add(line)

    subs = sorted(found)
    return {"ok": True, "domain": domain, "count": len(subs), "subdomains": subs[:500]}


register(Tool(
    name="subdomain_enum",
    description="Enumerate subdomains via crt.sh and (if present) subfinder.",
    parameters={
        "type": "object",
        "properties": {
            "domain": {"type": "string"},
            "use_subfinder": {"type": "boolean", "default": True},
        },
        "required": ["domain"],
    },
    run=subdomain_enum,
    tags=["recon"],
))


# ── http_probe ───────────────────────────────────────────────────────────────
_TECH_SIGS = [
    ("WordPress",   re.compile(r"wp-content|wp-includes|wordpress", re.I)),
    ("Drupal",      re.compile(r"Drupal\.settings|/sites/default/files", re.I)),
    ("Joomla",      re.compile(r"/components/com_|joomla!", re.I)),
    ("Laravel",     re.compile(r"laravel_session|X-Powered-By.*Laravel", re.I)),
    ("Django",      re.compile(r"csrfmiddlewaretoken", re.I)),
    ("Flask",       re.compile(r"Werkzeug", re.I)),
    ("Express",     re.compile(r"X-Powered-By: Express", re.I)),
    ("Nginx",       re.compile(r"^Server:\s*nginx", re.I | re.M)),
    ("Apache",      re.compile(r"^Server:\s*Apache", re.I | re.M)),
    ("Cloudflare",  re.compile(r"cf-ray|__cfduid", re.I)),
    ("React",       re.compile(r"__NEXT_DATA__|data-reactroot|_next/static", re.I)),
    ("Vue",         re.compile(r"__NUXT__|data-v-[0-9a-f]{8}", re.I)),
    ("PHP",         re.compile(r"X-Powered-By:\s*PHP", re.I)),
]


def http_probe(url: str, timeout: int = 10) -> dict:
    """GET a URL, return status, headers, title, tech signals."""
    if "://" not in url:
        url = "http://" + url
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            body = r.read(200_000).decode("utf-8", errors="ignore")
            headers = {k: v for k, v in r.headers.items()}
            status = r.status
            final_url = r.geturl()
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="ignore")
        except Exception:
            body = ""
        headers = {k: v for k, v in (e.headers or {}).items()}
        status = e.code
        final_url = url
    except Exception as e:
        return {"ok": False, "error": str(e)}

    title_m = re.search(r"<title>(.*?)</title>", body, re.I | re.S)
    title = title_m.group(1).strip()[:200] if title_m else ""

    hdr_text = "\n".join(f"{k}: {v}" for k, v in headers.items())
    tech = [name for name, pat in _TECH_SIGS if pat.search(hdr_text + "\n" + body)]

    return {
        "ok": True, "url": final_url, "status": status,
        "title": title, "technologies": tech,
        "headers": headers, "length": len(body),
    }


register(Tool(
    name="http_probe",
    description="Probe a URL: status, redirect target, title, tech fingerprint.",
    parameters={
        "type": "object",
        "properties": {"url": {"type": "string"}, "timeout": {"type": "integer", "default": 10}},
        "required": ["url"],
    },
    run=http_probe,
    tags=["recon", "web"],
))


# ── dir_discover ─────────────────────────────────────────────────────────────
_DEFAULT_WORDS = [
    "admin", "admin.php", "administrator", "api", "api/v1", "backup", "backup.zip",
    "config", "config.php", "config.json", ".env", ".env.local", ".git/config",
    ".git/HEAD", ".svn/entries", "db.sql", "database.sql", "dump.sql", "wp-admin",
    "wp-login.php", "wp-config.php", "phpinfo.php", "test.php", "robots.txt",
    "sitemap.xml", "server-status", "actuator", "actuator/env", ".DS_Store",
    "login", "logout", "dashboard", "upload", "uploads", "files", "static",
    "assets", "console", "debug", "phpmyadmin", "webdav", "swagger.json",
    "openapi.json", "metrics",
]


def _fetch_status(base: str, word: str, timeout: int):
    url = base.rstrip("/") + "/" + word.lstrip("/")
    try:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": UA})
        ctx = ssl._create_unverified_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return {"url": url, "status": r.status, "length": int(r.headers.get("Content-Length") or 0)}
    except urllib.error.HTTPError as e:
        return {"url": url, "status": e.code, "length": 0}
    except Exception:
        return None


def dir_discover(url: str, wordlist: list = None, timeout: int = 5, workers: int = 30,
                 interesting_codes: list = None) -> dict:
    """Content discovery against a base URL. Returns hits with non-404 status."""
    words = wordlist or _DEFAULT_WORDS
    codes = set(interesting_codes or [200, 201, 301, 302, 401, 403])
    if "://" not in url:
        url = "http://" + url
    hits = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_fetch_status, url, w, timeout) for w in words]
        for f in as_completed(futs):
            r = f.result()
            if r and r["status"] in codes:
                hits.append(r)
    hits.sort(key=lambda x: (x["status"], x["url"]))
    return {"ok": True, "base": url, "tested": len(words), "hits": hits}


register(Tool(
    name="dir_discover",
    description="Discover hidden paths on a web host from a wordlist.",
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "wordlist": {"type": "array", "items": {"type": "string"}},
            "timeout": {"type": "integer", "default": 5},
            "workers": {"type": "integer", "default": 30},
            "interesting_codes": {"type": "array", "items": {"type": "integer"}},
        },
        "required": ["url"],
    },
    run=dir_discover,
    tags=["recon", "web"],
))
