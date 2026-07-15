"""Local, user-initiated beta diagnostic report export."""

from __future__ import annotations

import os
import platform
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from lingo.core.logging import _get_log_dir

_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_TOKEN = re.compile(r"(?i)(idtoken|refreshtoken|authorization)[=:]\s*[^\s,]+")


def _redact(text: str) -> str:
    text = _EMAIL.sub("<email-redacted>", text)
    return _TOKEN.sub(r"\1=<redacted>", text)


def export_beta_report(destination: str) -> str:
    """Write a ZIP only when explicitly invoked by the user."""
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "app": "Lingo",
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "frozen": bool(getattr(sys, "frozen", False)),
    }
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("report.txt", "\n".join(f"{key}: {value}" for key, value in report.items()) + "\n")
        for path in Path(_get_log_dir()).glob("lingo.log*"):
            try:
                archive.writestr(f"logs/{path.name}", _redact(path.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
    return destination
