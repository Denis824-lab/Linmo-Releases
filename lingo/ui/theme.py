"""Центральное управление темой приложения.

Палитра определяет все ключевые цвета для светлого и тёмного режимов.
Компоненты UI берут цвета через `get_palette()`, а `set_palette()`
вызывается при смене темы — все виджеты перерисовываются через
связанные методы `_apply_style()`.
"""

from __future__ import annotations

_current_palette: dict[str, str] = {}


def get_palette() -> dict[str, str]:
    """Вернуть текущую палитру. Если ещё не задана — вернёт тёмную."""
    return _current_palette or _build_palette("dark")


def set_palette(mode: str, has_bg: bool = False) -> dict[str, str]:
    """Установить палитру по режиму ('dark' / 'light') и вернуть её."""
    global _current_palette
    _current_palette = _build_palette(mode, has_bg)
    return _current_palette


def _build_palette(mode: str, has_bg: bool = False) -> dict[str, str]:
    if mode == "light":
        return {
            "base": "#f4f6f8",
            "sidebar_bg": "#e8ecf0",
            "sidebar_border": "#d0d5dc",
            "text": "#1f2328",
            "muted": "#5f6b7a",
            "muted_text": "#6b7280",
            "field_label": "#4d5968",
            "card": "rgba(255,255,255,0.82)" if has_bg else "#ffffff",
            "card_border": "rgba(70,84,102,0.14)",
            "edit_bg": "rgba(255,255,255,0.90)" if has_bg else "#ffffff",
            "btn_bg": "#e4e8ee",
            "btn_hover": "#d7dde6",
            "tab_bg": "#ffffff",
            "tab_border": "#d0d5dc",
            "tab_text": "#5f6b7a",
            "tab_active_text": "#1f2328",
            "input_bg": "#ffffff",
            "input_border": "#d0d5dc",
            "status_bg": "#edf1f5",
            "accent": "#2f6dd5",
            "accent_hover": "#3879e0",
            "accent_pressed": "#2a5fc0",
            "success": "#2ecc71",
            "surface": "#f8f9fa",
            "surface_elevated": "#ffffff",
            "border_subtle": "rgba(0,0,0,0.06)",
            "border_default": "rgba(0,0,0,0.12)",
        }
    return {
        "base": "#2b2b2b",
        "sidebar_bg": "#1e1e1e",
        "sidebar_border": "#303030",
        "text": "#e8e8e8",
        "muted": "#a8b0bb",
        "muted_text": "#8a929e",
        "field_label": "#aeb5bf",
        "card": "rgba(255,255,255,0.04)",
        "card_border": "rgba(255,255,255,0.08)",
        "edit_bg": "rgba(30,30,30,170)" if has_bg else "#1f1f1f",
        "btn_bg": "#3a3a3a",
        "btn_hover": "#474747",
        "tab_bg": "#1f1f1f",
        "tab_border": "#3a3a3a",
        "tab_text": "#cdd2db",
        "tab_active_text": "#ffffff",
        "input_bg": "#1f1f1f",
        "input_border": "#404040",
        "status_bg": "#2b2b2b",
        "accent": "#2f6dd5",
        "accent_hover": "#3879e0",
        "accent_pressed": "#2a5fc0",
        "success": "#2ecc71",
        "surface": "#2b2b2b",
        "surface_elevated": "#333333",
        "border_subtle": "rgba(255,255,255,0.06)",
        "border_default": "rgba(255,255,255,0.08)",
    }
