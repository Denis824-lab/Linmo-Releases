"""Автоопределение языка системы для i18n."""

from __future__ import annotations

from PySide6.QtCore import QLocale


def detect_system_language() -> str:
    """Определить двухбуквенный код языка системы (ru, en, ...)."""
    locale = QLocale.system()
    lang = locale.language()
    mapping = {
        QLocale.Language.Russian: "ru",
        QLocale.Language.English: "en",
    }
    return mapping.get(lang, "ru")
