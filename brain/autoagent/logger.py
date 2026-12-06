"""
HexMind structured logger.
Single configuration surface; call get_logger(__name__) anywhere.
Rotating file at ~/.hexmind/logs/hexmind.log, stderr at WARNING+.
"""

import logging
import logging.handlers
import os
import sys
from pathlib import Path

_CONFIGURED = False
_LOG_DIR = Path.home() / ".hexmind" / "logs"


def _configure():
    global _CONFIGURED
    if _CONFIGURED:
        return
    _LOG_DIR.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger("hexmind")
    root.setLevel(logging.DEBUG)
    root.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    fh = logging.handlers.RotatingFileHandler(
        _LOG_DIR / "hexmind.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    root.addHandler(fh)

    level = os.environ.get("HEXMIND_LOG_STDERR", "WARNING").upper()
    sh = logging.StreamHandler(sys.stderr)
    sh.setLevel(getattr(logging, level, logging.WARNING))
    sh.setFormatter(fmt)
    root.addHandler(sh)

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    _configure()
    if not name.startswith("hexmind"):
        name = f"hexmind.{name}"
    return logging.getLogger(name)
