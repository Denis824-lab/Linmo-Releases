"""Централизованная i18n-система Lingo.

Использование:
    from lingo.i18n import t, set_language, current_language
    label = QLabel(t("sidebar.translator"))
    status.showMessage(t("translator.status_ready"))
"""

from __future__ import annotations

import json
import os
from pathlib import Path

_translations: dict[str, str] = {}
_current_language: str = "ru"
_initialized: bool = False

_LOCALES_DIR = Path(__file__).parent / "locales"


def init_i18n(lang: str | None = None) -> None:
    """Инициализировать i18n: загрузить JSON-файлы локалей.

    Args:
        lang: код языка ('ru', 'en', 'auto'). Если None — определяется автоматически.
    """
    global _current_language, _initialized
    if _initialized:
        return

    if lang is None or lang == "auto":
        from lingo.i18n.detect import detect_system_language
        lang = detect_system_language()

    _current_language = lang
    _load_locale(lang)
    _initialized = True


def set_language(lang: str) -> None:
    """Сменить язык и перезагрузить переводы."""
    global _current_language
    if lang == "auto":
        from lingo.i18n.detect import detect_system_language
        lang = detect_system_language()
    _current_language = lang
    _load_locale(lang)


def current_language() -> str:
    """Текущий двухбуквенный код языка."""
    return _current_language


def t(key: str, **kwargs: object) -> str:
    """Перевод строки по ключу.

    Если ключ не найден — возвращает сам ключ (fallback).
    Поддерживает форматирование: t("key", name="Lingo") → "Hello, Lingo!"
    """
    if not _initialized:
        init_i18n()

    value = _translations.get(key, key)
    if kwargs:
        try:
            return value.format(**kwargs)
        except (KeyError, IndexError):
            return value
    return value


def _load_locale(lang: str) -> None:
    """Загрузить JSON-файл локали."""
    global _translations
    locale_file = _LOCALES_DIR / f"{lang}.json"
    if locale_file.exists():
        with open(locale_file, "r", encoding="utf-8") as f:
            _translations = json.load(f)
    else:
        _translations = {}
