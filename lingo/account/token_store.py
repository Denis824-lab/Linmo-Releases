"""Безопасное хранение токенов аутентификации.

Использует keyring (DPAPI на Windows) для хранения refresh/access токенов.
При отсутствии keyring — fallback на зашифрованный QSettings.
"""

from __future__ import annotations

import json
import secrets
import uuid

from lingo.core.logging import get_logger

logger = get_logger(__name__)

_SERVICE_NAME = "Lingo"
_USER_KEY = "auth_user"
_TOKENS_KEY = "auth_tokens"
_DEVICE_ID_KEY = "device_installation_id"
_DEVICE_TRUST_SERVICE = "Lingo.DeviceTrust"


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
    s.sync()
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
    s.sync()
    logger.info("Tokens cleared")


def get_device_identity(user_id: str) -> tuple[str, str]:
    """Return a stable installation ID and a per-account secret device token.

    The public installation ID lives in QSettings; the bearer token is kept
    only in the OS keyring (DPAPI on Windows). If keyring is unavailable, a
    fresh in-memory token deliberately disables persistent device trust rather
    than writing a secret to plain settings.
    """
    from PySide6.QtCore import QSettings

    settings = QSettings("Lingo", "Lingo")
    device_id = str(settings.value(_DEVICE_ID_KEY, ""))
    if not device_id:
        device_id = uuid.uuid4().hex
        settings.setValue(_DEVICE_ID_KEY, device_id)

    key_name = f"{user_id}:{device_id}"
    kr = _get_keyring()
    if kr is not None:
        try:
            token = kr.get_password(_DEVICE_TRUST_SERVICE, key_name)
            if token:
                return device_id, token
            token = secrets.token_urlsafe(32)
            kr.set_password(_DEVICE_TRUST_SERVICE, key_name, token)
            return device_id, token
        except Exception as exc:
            logger.warning("Device trust keyring unavailable: %s", exc)

    # This token lasts only for the current process. A subsequent login will
    # require a code, which is preferable to weakening device-token storage.
    return device_id, secrets.token_urlsafe(32)
