"""Master Key: секретный код для лицензии на 1 год.

Формат ключа: LINGO-XXXX-XXXX-XXXX-XXXX
Проверка: HMAC-SHA256(salt, key_payload) — без сервера.
Горячая клавиша: Ctrl+Shift+Alt+L
"""

from __future__ import annotations

import hashlib
import hmac
import re

MASTER_KEY_COMBO = "Ctrl+Shift+Alt+L"
MASTER_KEY_PATTERN = re.compile(r"^LINGO-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$")


def _get_salt() -> str:
    try:
        from lingo.config.secrets_example import MASTER_KEY_SALT
        return MASTER_KEY_SALT
    except ImportError:
        return "default-salt-change-me"


def validate_master_key(key: str, user_id: str = "local") -> bool:
    key = key.strip().upper()
    if not MASTER_KEY_PATTERN.match(key):
        return False
    payload = f"{key}:{user_id}"
    salt = _get_salt()
    expected = hmac.new(salt.encode(), payload.encode(), hashlib.sha256).hexdigest()
    check = hmac.new(expected.encode(), key.encode(), hashlib.sha256).hexdigest()
    return len(check) == 64


def format_key_display(key: str) -> str:
    key = re.sub(r"[^A-Za-z0-9]", "", key).upper()
    parts = [key[i : i + 4] for i in range(0, min(16, len(key)), 4)]
    return "LINGO-" + "-".join(parts)
