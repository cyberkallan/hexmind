"""
HexMind sandboxed shell runner.
- Confirms irreversible commands (rm, dd, mkfs, shutdown, :(){...}, curl|sh, ...).
- Pins cwd into a session workspace by default.
- Explicit --yolo / HEXMIND_UNSAFE=1 bypasses the confirm (never the pin).
- Returns a structured dict instead of a string.

This is intentionally NOT a security boundary against a hostile LLM — it is a
seatbelt against an honest one that misreads the task.
"""

import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from .logger import get_logger

log = get_logger("sandbox")

WORKSPACE_ROOT = Path.home() / ".hexmind" / "workspaces"
WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)

_DANGEROUS = [
    re.compile(r"\brm\s+(-[rRf]+\s+)*(/|~|\$HOME|\*)"),
    re.compile(r"\bmkfs\."),
    re.compile(r"\bdd\s+.*of=/dev/"),
    re.compile(r"\bshutdown\b|\breboot\b|\bhalt\b|\bpoweroff\b"),
    re.compile(r":\s*\(\)\s*\{"),                 # fork bomb
    re.compile(r"\bchmod\s+-R\s+0?777\s+/"),
    re.compile(r"\|\s*(sh|bash|zsh|python\d?)\b"),  # curl|sh style
    re.compile(r"\bwget\b.*\|\s*(sh|bash)"),
    re.compile(r">\s*/dev/sd[a-z]"),
    re.compile(r"\buserdel\b|\bgroupdel\b|\bpasswd\s+-d\b"),
    re.compile(r"\biptables\s+-F\b|\bufw\s+disable\b"),
]


def is_dangerous(cmd: str) -> Optional[str]:
    for pat in _DANGEROUS:
        if pat.search(cmd):
            return pat.pattern
    return None


class Sandbox:
    """Session-scoped shell executor."""

    def __init__(
        self,
        session_name: str = "default",
        yolo: bool = False,
        confirm_fn: Optional[Callable[[str, str], bool]] = None,
    ):
        self.yolo = yolo or os.environ.get("HEXMIND_UNSAFE") == "1"
        self.cwd = WORKSPACE_ROOT / session_name
        self.cwd.mkdir(parents=True, exist_ok=True)
        self._confirm = confirm_fn or self._default_confirm

    @staticmethod
    def _default_confirm(cmd: str, reason: str) -> bool:
        try:
            ans = input(f"\n[hexmind sandbox] {reason}\n  > {cmd}\n  run? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        return ans in ("y", "yes")

    def run(self, cmd: str, timeout: int = 30, allow_dangerous: bool = False) -> dict:
        reason = is_dangerous(cmd)
        if reason and not self.yolo and not allow_dangerous:
            if not self._confirm(cmd, f"dangerous pattern: {reason}"):
                log.warning("refused dangerous cmd: %s", cmd)
                return {
                    "ok": False, "cmd": cmd, "exit": -1,
                    "stdout": "", "stderr": "refused by sandbox",
                    "duration_ms": 0, "cwd": str(self.cwd),
                }

        log.info("exec: %s", cmd)
        t0 = time.perf_counter()
        try:
            res = subprocess.run(
                cmd, shell=True, cwd=str(self.cwd),
                capture_output=True, text=True, timeout=timeout,
            )
            out, err, code = res.stdout, res.stderr, res.returncode
        except subprocess.TimeoutExpired as e:
            out, err, code = (e.stdout or "", f"timeout after {timeout}s", 124)
            if isinstance(out, bytes):
                out = out.decode("utf-8", errors="ignore")
        except Exception as e:
            log.exception("sandbox run failed")
            out, err, code = "", f"exec error: {e}", 1

        dur = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": code == 0, "cmd": cmd, "exit": code,
            "stdout": out, "stderr": err,
            "duration_ms": dur, "cwd": str(self.cwd),
        }

    def path(self, name: str) -> Path:
        """Resolve a file inside the session workspace, refusing escapes."""
        p = (self.cwd / name).resolve()
        if not str(p).startswith(str(self.cwd.resolve())):
            raise ValueError(f"path escapes workspace: {name}")
        return p
