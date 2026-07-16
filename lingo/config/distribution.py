"""Distribution-channel detection kept separate from product release policy.

The Store package contains a small marker file at its root.  This lets the
application use Microsoft Store updates without changing the beta/production
entitlement policy configured in ``secrets.py``.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys


_STORE_CHANNEL = "store"
_DIRECT_CHANNEL = "direct"
_MARKER_NAME = "DISTRIBUTION_CHANNEL"


def _bundle_roots() -> tuple[Path, ...]:
    """Return trustworthy locations that can contain packaged build metadata."""
    roots: list[Path] = []
    frozen_root = getattr(sys, "_MEIPASS", "")
    if frozen_root:
        roots.append(Path(frozen_root))
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    return tuple(dict.fromkeys(roots))


def distribution_channel() -> str:
    """Return ``store`` only for an explicitly marked Store build.

    ``LINGO_DISTRIBUTION_CHANNEL`` is intentionally supported for local QA.
    Production packages use the immutable marker bundled by the MSIX script.
    Unknown values safely fall back to the direct-distribution behaviour.
    """
    override = os.environ.get("LINGO_DISTRIBUTION_CHANNEL", "").strip().lower()
    if override in {_STORE_CHANNEL, _DIRECT_CHANNEL}:
        return override

    for root in _bundle_roots():
        try:
            channel = (root / _MARKER_NAME).read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        if channel == _STORE_CHANNEL:
            return _STORE_CHANNEL
    return _DIRECT_CHANNEL


def is_store_distribution() -> bool:
    """Whether this executable is delivered and updated by Microsoft Store."""
    return distribution_channel() == _STORE_CHANNEL
