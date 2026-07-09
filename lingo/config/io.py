"""Импорт/экспорт настроек Lingo.

Экспортирует и импортирует настройки QSettings в JSON-файл
для переноса между компьютерами.
"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QSettings

_EXPORT_KEYS = [
    "language",
    "theme_mode",
    "hk_screen",
    "hk_voice",
    "hk_video",
    "hk_call",
    "hk_quick",
    "sub_font_size",
    "sub_opacity",
    "sub_bg_color",
    "bg_image",
    "onboarding_done",
    "font_size",
    "mascot_enabled",
    "mascot_position",
]


def export_settings(path: str) -> None:
    """Экспортировать настройки в JSON-файл."""
    settings = QSettings("Lingo", "Lingo")
    data: dict[str, object] = {}
    for key in _EXPORT_KEYS:
        value = settings.value(key)
        if value is not None:
            data[key] = value
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def import_settings(path: str) -> None:
    """Импортировать настройки из JSON-файла."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    settings = QSettings("Lingo", "Lingo")
    for key, value in data.items():
        if key in _EXPORT_KEYS:
            settings.setValue(key, value)
