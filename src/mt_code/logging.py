"""Loggers for mt-code, all under ``mt_code``.

Importing the package installs no output handler: records propagate to whatever the
host application set up. Command-line programs call :func:`configure`, which writes to
stderr and redacts credential-like substrings.
"""

from __future__ import annotations

import logging
import re
import sys

_SECRET_PATTERNS = [
    re.compile(r"(access_token=)[A-Za-z0-9._\-]+"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+"),
    re.compile(r"(api[_-]?key\"?\s*[:=]\s*\"?)[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
    re.compile(r"\b(sk-)[A-Za-z0-9_-]{4,}"),
]

_COLORS = {
    "DEBUG": "\033[36m",
    "INFO": "\033[32m",
    "WARNING": "\033[33m",
    "ERROR": "\033[31m",
    "CRITICAL": "\033[41m",
}
_RESET = "\033[0m"
_CONFIGURED = False

logging.getLogger("mt_code").addHandler(logging.NullHandler())


def redact(text: str) -> str:
    for pat in _SECRET_PATTERNS:
        text = pat.sub(r"\1[REDACTED]", text)
    return text


class _ColorRedactFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = redact(super().format(record))
        color = _COLORS.get(record.levelname, "")
        return f"{color}{msg}{_RESET}" if color and sys.stderr.isatty() else msg


def configure(level: str = "INFO") -> None:
    """Log to stderr. For programs, not for libraries that embed mt-code."""
    global _CONFIGURED
    if _CONFIGURED:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        _ColorRedactFormatter("%(asctime)s %(levelname)-7s %(name)s | %(message)s", "%H:%M:%S")
    )
    root = logging.getLogger("mt_code")
    root.setLevel(level)
    root.addHandler(handler)
    root.propagate = False
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"mt_code.{name}")
