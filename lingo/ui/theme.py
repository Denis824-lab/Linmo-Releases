"""Centralized application theme tokens."""

from __future__ import annotations

_current_palette: dict[str, str] = {}


def get_palette() -> dict[str, str]:
    return _current_palette or _build_palette("dark")


def set_palette(mode: str, has_bg: bool = False) -> dict[str, str]:
    global _current_palette
    _current_palette = _build_palette(mode, has_bg)
    return _current_palette


def _build_palette(mode: str, has_bg: bool = False) -> dict[str, str]:
    if mode == "light":
        return {
            "base": "#f3f5f8",
            "base_alt": "#edf1f6",
            "sidebar_bg": "#e9edf3",
            "sidebar_border": "#d6dde8",
            "text": "#172033",
            "muted": "#5f6d82",
            "muted_text": "#718096",
            "field_label": "#516074",
            "card": "rgba(255,255,255,0.88)" if has_bg else "#ffffff",
            "card_border": "rgba(35,52,84,0.10)",
            "edit_bg": "rgba(255,255,255,0.95)" if has_bg else "#ffffff",
            "btn_bg": "#e6ebf2",
            "btn_hover": "#d9e2ef",
            "btn_pressed": "#ced9ea",
            "tab_bg": "#ffffff",
            "tab_border": "#d6dde8",
            "tab_text": "#607089",
            "tab_active_text": "#172033",
            "input_bg": "#ffffff",
            "input_border": "#ced7e3",
            "input_focus": "#2f6dd5",
            "status_bg": "#e8edf5",
            "accent": "#2f6dd5",
            "accent_hover": "#3a79de",
            "accent_pressed": "#285fbd",
            "accent_soft": "rgba(47,109,213,0.10)",
            "success": "#2faf62",
            "warning": "#d39b2f",
            "danger": "#d45555",
            "surface": "#f8fafc",
            "surface_alt": "#f1f5f9",
            "surface_elevated": "#ffffff",
            "surface_overlay": "rgba(255,255,255,0.78)",
            "border_subtle": "rgba(23,32,51,0.06)",
            "border_default": "rgba(23,32,51,0.10)",
            "border_strong": "rgba(23,32,51,0.18)",
            "scrollbar": "rgba(23,32,51,0.16)",
            "scrollbar_hover": "rgba(23,32,51,0.24)",
            "selection": "rgba(47,109,213,0.22)",
        }
    return {
        "base": "#161a22",
        "base_alt": "#1a1f29",
        "sidebar_bg": "#11151d",
        "sidebar_border": "#232936",
        "text": "#f3f6fb",
        "muted": "#a6b0c0",
        "muted_text": "#7f8a9b",
        "field_label": "#bbc5d3",
        "card": "rgba(255,255,255,0.04)",
        "card_border": "rgba(255,255,255,0.08)",
        "edit_bg": "rgba(19,24,33,0.86)" if has_bg else "#151b24",
        "btn_bg": "#242b37",
        "btn_hover": "#2d3645",
        "btn_pressed": "#384354",
        "tab_bg": "#1a202a",
        "tab_border": "#293142",
        "tab_text": "#b9c2cf",
        "tab_active_text": "#ffffff",
        "input_bg": "#141b24",
        "input_border": "#313a49",
        "input_focus": "#4d8dff",
        "status_bg": "#131821",
        "accent": "#3b7cff",
        "accent_hover": "#4a89ff",
        "accent_pressed": "#2d68da",
        "accent_soft": "rgba(59,124,255,0.16)",
        "success": "#35c16f",
        "warning": "#e0a53c",
        "danger": "#e16464",
        "surface": "#171d26",
        "surface_alt": "#1d2430",
        "surface_elevated": "#202734",
        "surface_overlay": "rgba(18,24,33,0.74)",
        "border_subtle": "rgba(255,255,255,0.05)",
        "border_default": "rgba(255,255,255,0.09)",
        "border_strong": "rgba(255,255,255,0.16)",
        "scrollbar": "rgba(255,255,255,0.14)",
        "scrollbar_hover": "rgba(255,255,255,0.24)",
        "selection": "rgba(77,141,255,0.26)",
    }
