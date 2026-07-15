"""Activation-code formatting helpers.

Actual validation happens only in the Firebase entitlement service.  A desktop
binary cannot safely keep an activation secret.
"""

from __future__ import annotations

import re

MASTER_KEY_COMBO = "Ctrl+Shift+Alt+L"
MASTER_KEY_PATTERN = re.compile(r"^LINGO-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$")


def validate_master_key(key: str, user_id: str = "local") -> bool:
    """Deprecated compatibility stub; never approve an offline code."""
    return False


def format_key_display(key: str) -> str:
    key = re.sub(r"[^A-Za-z0-9]", "", key).upper()
    parts = [key[i : i + 4] for i in range(0, min(16, len(key)), 4)]
    return "LINGO-" + "-".join(parts)
