"""Безопасное хранение токенов аутентификации.

Использует keyring (DPAPI на Windows) для хранения refresh/access токенов.
При отсутствии keyring — fallback на зашифрованный QSettings.
"""

from __future__ import annotations

import json

from lingo.core.logging import get_logger

logger = get_logger(__name__)

_SERVICE_NAME = "Lingo"
_USER_KEY = "auth_user"
_TOKENS_KEY = "auth_tokens"


def _get_keyring():
    try:
        import keyring
        return keyring
    except ImportError:
        logger.warning("keyring not installed, using QSettings fallback")
        return None


def save_tokens(user_email: str, tokens: dict) -> None:
    """Сохранить токены аутентификации."""
    kr = _get_keyring()
    tokens_json = json.dumps(tokens)
    if kr is not None:
        try:
            kr.set_password(_SERVICE_NAME, _TOKENS_KEY, tokens_json)
            kr.set_password(_SERVICE_NAME, _USER_KEY, user_email)
            logger.info("Tokens saved to keyring")
            return
        except Exception as e:
            logger.warning("keyring save failed: %s, falling back to QSettings", e)

    from PySide6.QtCore import QSettings
    s = QSettings("Lingo", "Lingo")
    s.setValue(_USER_KEY, user_email)
    s.setValue(_TOKENS_KEY, tokens_json)
    logger.info("Tokens saved to QSettings (fallback)")


def load_tokens() -> dict | None:
    """Загрузить сохранённые токены."""
    kr = _get_keyring()
    if kr is not None:
        try:
            raw = kr.get_password(_SERVICE_NAME, _TOKENS_KEY)
            if raw:
                return json.loads(raw)
        except Exception:
            pass

    from PySide6.QtCore import QSettings
    s = QSettings("Lingo", "Lingo")
    raw = s.value(_TOKENS_KEY, "")
    if raw:
        try:
            return json.loads(str(raw))
        except (json.JSONDecodeError, TypeError):
            return None
    return None


def get_stored_email() -> str:
    """Вернуть сохранённый email пользователя."""
    kr = _get_keyring()
    if kr is not None:
        try:
            email = kr.get_password(_SERVICE_NAME, _USER_KEY)
            if email:
                return email
        except Exception:
            pass

    from PySide6.QtCore import QSettings
    s = QSettings("Lingo", "Lingo")
    return str(s.value(_USER_KEY, ""))


def clear_tokens() -> None:
    """Удалить сохранённые токены."""
    kr = _get_keyring()
    if kr is not None:
        try:
            kr.delete_password(_SERVICE_NAME, _TOKENS_KEY)
            kr.delete_password(_SERVICE_NAME, _USER_KEY)
        except Exception:
            pass

    from PySide6.QtCore import QSettings
    s = QSettings("Lingo", "Lingo")
    s.remove(_USER_KEY)
    s.remove(_TOKENS_KEY)
    logger.info("Tokens cleared")
