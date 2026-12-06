"""
Session context — rolling state the agent (and any tool) can read and write.

Scope: process-local singleton. One target/host, sets of discovered endpoints
and reflected parameters, and a running list of findings tagged by tool.
Everything is in-memory; `save()`/`load()` persist to
~/.hexmind/sessions/<session-id>.json for cross-process continuity.

Design goals:
- Any tool can `session.add_endpoint(url)` after an http_probe. The agent
  then sees the same list without having to be told.
- A tool's args can default to `session.target` when the user asked "scan it"
  with no host.
- The report generator pulls the findings list straight from here.
"""

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .logger import get_logger

log = get_logger("session")

_SESSIONS_DIR = Path.home() / ".hexmind" / "sessions"
_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)


class Session:
    """Thread-safe current-target + discovery cache."""

    def __init__(self, session_id: Optional[str] = None):
        self.id = session_id or uuid.uuid4().hex[:12]
        self.started_at = time.time()
        self.target: str = ""          # host or domain
        self.base_url: str = ""        # full URL if known
        self.endpoints: List[str] = [] # URLs seen (http_probe, dir_discover)
        self.params: List[str] = []    # reflected param names (param_discover)
        self.subdomains: List[str] = []
        self.open_ports: List[Dict[str, Any]] = []
        self.findings: List[Dict[str, Any]] = []
        self.notes: List[str] = []
        self._lock = threading.Lock()

    # ── target ────────────────────────────────────────────────────────────
    def set_target(self, target: str):
        with self._lock:
            if target.startswith(("http://", "https://")):
                self.base_url = target
                self.target = urlparse(target).hostname or target
            else:
                self.target = target
                if not self.base_url:
                    self.base_url = f"http://{target}"
            log.info("target set: %s (base=%s)", self.target, self.base_url)

    def default_url(self, provided: str = "") -> str:
        """Return `provided` if non-empty, else the session base_url."""
        if provided:
            return provided
        return self.base_url

    def default_host(self, provided: str = "") -> str:
        if provided:
            return provided
        return self.target

    # ── discovery ─────────────────────────────────────────────────────────
    def add_endpoint(self, url: str):
        with self._lock:
            if url and url not in self.endpoints:
                self.endpoints.append(url)

    def add_param(self, name: str):
        with self._lock:
            if name and name not in self.params:
                self.params.append(name)

    def add_subdomain(self, sub: str):
        with self._lock:
            if sub and sub not in self.subdomains:
                self.subdomains.append(sub)

    def add_open_ports(self, host: str, ports: List[Dict[str, Any]]):
        with self._lock:
            for p in ports:
                row = {"host": host, **p}
                if row not in self.open_ports:
                    self.open_ports.append(row)

    def add_finding(self, tool: str, f: Dict[str, Any]):
        with self._lock:
            f = dict(f)
            f.setdefault("tool", tool)
            f.setdefault("ts", time.time())
            self.findings.append(f)

    def add_findings(self, tool: str, findings: List[Dict[str, Any]]):
        for f in findings or []:
            self.add_finding(tool, f)

    # ── persistence ───────────────────────────────────────────────────────
    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "started_at": self.started_at,
            "target": self.target,
            "base_url": self.base_url,
            "endpoints": list(self.endpoints),
            "params": list(self.params),
            "subdomains": list(self.subdomains),
            "open_ports": list(self.open_ports),
            "findings": list(self.findings),
            "notes": list(self.notes),
        }

    def save(self) -> str:
        path = _SESSIONS_DIR / f"{self.id}.json"
        path.write_text(json.dumps(self.to_dict(), indent=2, default=str))
        return str(path)

    @classmethod
    def load(cls, path: str) -> "Session":
        data = json.loads(Path(path).read_text())
        s = cls(session_id=data.get("id"))
        s.started_at = data.get("started_at", time.time())
        s.target = data.get("target", "")
        s.base_url = data.get("base_url", "")
        s.endpoints = data.get("endpoints", [])
        s.params = data.get("params", [])
        s.subdomains = data.get("subdomains", [])
        s.open_ports = data.get("open_ports", [])
        s.findings = data.get("findings", [])
        s.notes = data.get("notes", [])
        return s

    def summary(self) -> Dict[str, Any]:
        from .findings import highest
        return {
            "session_id": self.id,
            "target": self.target or "(not set)",
            "base_url": self.base_url,
            "endpoints": len(self.endpoints),
            "params_reflected": len(self.params),
            "subdomains": len(self.subdomains),
            "open_ports": len(self.open_ports),
            "findings": len(self.findings),
            "max_severity": highest(self.findings),
        }


# Process-local singleton
_SESSION: Optional[Session] = None
_LOCK = threading.Lock()


def current() -> Session:
    global _SESSION
    with _LOCK:
        if _SESSION is None:
            _SESSION = Session()
        return _SESSION


def reset(session_id: Optional[str] = None) -> Session:
    global _SESSION
    with _LOCK:
        _SESSION = Session(session_id=session_id)
        return _SESSION
