"""Lingo's shared visual language: tokens and global Qt stylesheet."""

from __future__ import annotations

from typing import Final

SPACING: Final = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 24, "2xl": 32}
RADIUS: Final = {"sm": 8, "md": 12, "lg": 16, "xl": 20, "pill": 999}

_current_palette: dict[str, str] = {}


def get_palette() -> dict[str, str]:
    """Return the active palette without exposing mutable module state."""
    return _current_palette or _build_palette("dark")


def set_palette(mode: str, has_bg: bool = False) -> dict[str, str]:
    """Select an application palette and return it for page-specific styling."""
    global _current_palette
    _current_palette = _build_palette(mode, has_bg)
    return _current_palette


def _build_palette(mode: str, has_bg: bool = False) -> dict[str, str]:
    if mode == "light":
        return {
            "mode": "light", "base": "#F8F9FA", "base_alt": "#F1F3F5",
            "sidebar_bg": "#FFFFFF", "sidebar_border": "rgba(24, 32, 44, 0.07)",
            "text": "#171A1F", "muted": "#606873", "muted_text": "#7B838E",
            "field_label": "#4C5561", "card": "rgba(255,255,255,0.90)" if has_bg else "#FFFFFF",
            "card_border": "rgba(24, 32, 44, 0.06)", "edit_bg": "rgba(255,255,255,0.94)" if has_bg else "#FFFFFF",
            "btn_bg": "#FFFFFF", "btn_hover": "#EEF2F7", "btn_pressed": "#E3E9F1",
            "tab_bg": "#FFFFFF", "tab_border": "rgba(24, 32, 44, 0.07)",
            "tab_text": "#707985", "tab_active_text": "#171A1F", "input_bg": "#FFFFFF",
            "input_border": "rgba(24, 32, 44, 0.10)", "input_focus": "#2D5BFF",
            "status_bg": "#FFFFFF", "accent": "#2D5BFF", "accent_hover": "#224BE6",
            "accent_pressed": "#193BC4", "accent_soft": "rgba(45, 91, 255, 0.10)",
            "success": "#178C50", "warning": "#B87413", "danger": "#D64242",
            "surface": "#FFFFFF", "surface_alt": "#F1F3F5", "surface_elevated": "#FFFFFF",
            "surface_overlay": "rgba(248,249,250,0.86)", "border_subtle": "rgba(24,32,44,0.05)",
            "border_default": "rgba(24,32,44,0.08)", "border_strong": "rgba(24,32,44,0.16)",
            "scrollbar": "rgba(49,58,71,0.20)", "scrollbar_hover": "rgba(49,58,71,0.34)",
            "selection": "rgba(45,91,255,0.18)", "focus_ring": "rgba(45,91,255,0.24)",
            "shadow": "rgba(20,28,40,0.10)", "overlay": "rgba(17,24,39,0.38)",
        }
    return {
        "mode": "dark", "base": "#0E0E0E", "base_alt": "#111111",
        "sidebar_bg": "#141414", "sidebar_border": "rgba(255,255,255,0.05)",
        "text": "#F2F2F3", "muted": "#ABADB2", "muted_text": "#88888E",
        "field_label": "#C8C8CD", "card": "rgba(26,26,26,0.94)" if has_bg else "#1A1A1A",
        "card_border": "rgba(255,255,255,0.05)", "edit_bg": "rgba(26,26,26,0.94)" if has_bg else "#1A1A1A",
        "btn_bg": "#202020", "btn_hover": "#292929", "btn_pressed": "#323232",
        "tab_bg": "#1A1A1A", "tab_border": "rgba(255,255,255,0.06)",
        "tab_text": "#95959B", "tab_active_text": "#F2F2F3", "input_bg": "#1A1A1A",
        "input_border": "rgba(255,255,255,0.08)", "input_focus": "#5A7DFF",
        "status_bg": "#141414", "accent": "#5A7DFF", "accent_hover": "#7692FF",
        "accent_pressed": "#4667E5", "accent_soft": "rgba(90,125,255,0.16)",
        "success": "#42C67A", "warning": "#F0B44C", "danger": "#F06B6B",
        "surface": "#1A1A1A", "surface_alt": "#232323", "surface_elevated": "#202020",
        "surface_overlay": "rgba(14,14,14,0.86)", "border_subtle": "rgba(255,255,255,0.05)",
        "border_default": "rgba(255,255,255,0.08)", "border_strong": "rgba(255,255,255,0.15)",
        "scrollbar": "rgba(255,255,255,0.16)", "scrollbar_hover": "rgba(255,255,255,0.30)",
        "selection": "rgba(90,125,255,0.28)", "focus_ring": "rgba(90,125,255,0.28)",
        "shadow": "rgba(0,0,0,0.28)", "overlay": "rgba(0,0,0,0.52)",
    }


def build_application_qss(p: dict[str, str]) -> str:
    """Build the complete Qt chrome reset and semantic component stylesheet."""
    chevron = "data:image/svg+xml;utf8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12'%3E%3Cpath d='M3 4.5 6 7.5 9 4.5' fill='none' stroke='%2388888E' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E"
    check = "data:image/svg+xml;utf8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12'%3E%3Cpath d='m2.2 6.1 2.3 2.3 5.3-5.1' fill='none' stroke='white' stroke-width='1.7' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E"
    return f"""
        * {{ outline: none; font-family: "Segoe UI Variable", "Segoe UI", sans-serif; }}
        QWidget {{ color: {p['text']}; background: transparent; font-size: 13px; }}
        QMainWindow, QDialog, QMessageBox, QWidget#central {{ background: {p['base']}; }}
        QLabel {{ background: transparent; }}
        QLabel#page_title, QLabel#history_title, QLabel#settings_title, QLabel#account_title,
        QLabel#subtitles_title, QLabel#translator_title {{ font-size: 26px; font-weight: 700; letter-spacing: 0; }}
        QLabel#page_subtitle, QLabel#history_subtitle, QLabel#subtitles_subtitle, QLabel#translator_subtitle {{ color: {p['muted_text']}; font-size: 13px; }}
        QLabel#update_eyebrow {{ color: {p['accent']}; font-size: 11px; font-weight: 700; letter-spacing: 1px; }}
        QLabel#update_title {{ font-size: 24px; font-weight: 750; }}
        QLabel#update_mark {{ min-width: 42px; max-width: 42px; min-height: 42px; max-height: 42px; border-radius: 21px; background: {p['accent_soft']}; color: {p['accent']}; font-size: 25px; font-weight: 700; qproperty-alignment: AlignCenter; }}
        QFrame#update_versions {{ background: {p['surface_alt']}; border: 1px solid {p['border_subtle']}; border-radius: 12px; }}
        QLabel#update_version_current {{ color: {p['muted']}; font-size: 12px; }}
        QLabel#update_version_next {{ color: {p['text']}; font-size: 12px; }}
        QLabel#update_version_arrow {{ color: {p['accent']}; font-size: 16px; font-weight: 700; }}
        QLabel#update_description, QLabel#update_notes, QLabel#update_status {{ color: {p['muted']}; font-size: 13px; line-height: 1.45; }}
        QProgressBar#update_progress {{ border: none; background: {p['surface_alt']}; border-radius: 4px; min-height: 8px; max-height: 8px; text-align: center; }}
        QProgressBar#update_progress::chunk {{ background: {p['accent']}; border-radius: 4px; }}
        QLabel#field_label {{ color: {p['field_label']}; font-size: 12px; font-weight: 600; }}
        QFrame#card_frame, QFrame#hover_card, QFrame#history_card, QFrame#empty_card,
        QFrame#account_card, QFrame#subtitle_mode_card, QFrame#translator_top_card,
        QFrame#translator_editors_card, QFrame#form_card, QFrame#preview_shell, QFrame#update_card {{
            background: {p['card']}; border: 1px solid {p['card_border']}; border-radius: 16px;
        }}
        QFrame#hover_card[hovered="true"], QFrame#history_card[hovered="true"],
        QFrame#subtitle_mode_card[active="true"] {{ background: {p['surface_alt']}; border-color: {p['border_strong']}; }}
        QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QKeySequenceEdit {{
            background: {p['input_bg']}; color: {p['text']}; border: 1px solid {p['input_border']};
            border-radius: 10px; padding: 8px 12px; selection-background-color: {p['selection']};
        }}
        QLineEdit:hover, QPlainTextEdit:hover, QTextEdit:hover, QComboBox:hover, QSpinBox:hover, QKeySequenceEdit:hover {{ border-color: {p['border_strong']}; }}
        QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus, QKeySequenceEdit:focus {{ border-color: {p['input_focus']}; }}
        QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {p['muted_text']}; background: {p['surface_alt']}; }}
        QComboBox {{ padding-right: 36px; min-height: 20px; }}
        QComboBox::drop-down {{ border: none; width: 34px; subcontrol-origin: padding; subcontrol-position: center right; }}
        QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
        QFrame#combo_popup {{ background: {p['surface_elevated']}; border: 1px solid {p['border_default']}; border-radius: 12px; padding: 4px; }}
        QFrame#combo_popup QListView, QComboBox QAbstractItemView {{ background: transparent; color: {p['text']}; border: none; outline: 0; }}
        QComboBox QAbstractItemView::item {{ min-height: 30px; padding: 5px 12px; border-radius: 7px; }}
        QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {{ background: transparent; color: {p['text']}; }}
        QSpinBox::up-button, QSpinBox::down-button {{ width: 0; height: 0; border: none; }}
        QSpinBox::up-arrow, QSpinBox::down-arrow {{ image: none; width: 0; height: 0; }}
        QPushButton, QToolButton {{ background: {p['btn_bg']}; color: {p['text']}; border: 1px solid {p['border_default']}; border-radius: 10px; min-height: 34px; padding: 7px 14px; font-weight: 600; }}
        QPushButton:hover, QToolButton:hover {{ background: {p['btn_hover']}; border-color: {p['border_strong']}; }}
        QPushButton:pressed, QToolButton:pressed {{ background: {p['btn_pressed']}; }}
        QPushButton:checked, QToolButton:checked {{ background: {p['accent_soft']}; color: {p['text']}; border-color: {p['accent']}; }}
        QPushButton:disabled, QToolButton:disabled {{ color: {p['muted_text']}; background: {p['surface_alt']}; border-color: {p['border_subtle']}; }}
        QPushButton#primary_btn, QPushButton#primary_btn_large, QPushButton#accent_btn, QPushButton#primary_action_button {{ background: {p['accent']}; color: white; border-color: {p['accent']}; }}
        QPushButton#primary_btn:hover, QPushButton#primary_btn_large:hover, QPushButton#accent_btn:hover, QPushButton#primary_action_button:hover {{ background: {p['accent_hover']}; border-color: {p['accent_hover']}; }}
        QPushButton#secondary_btn, QPushButton#ghost_btn, QPushButton#pill_btn, QPushButton#secondary_action_button {{ background: transparent; border-color: transparent; color: {p['muted']}; }}
        QPushButton#secondary_btn:hover, QPushButton#ghost_btn:hover, QPushButton#pill_btn:hover, QPushButton#secondary_action_button:hover {{ background: {p['btn_hover']}; color: {p['text']}; border-color: transparent; }}
        QPushButton#danger_btn {{ background: transparent; border-color: transparent; color: {p['danger']}; }}
        QPushButton#danger_btn:hover {{ background: rgba(224, 72, 72, 0.12); }}
        QCheckBox, QRadioButton {{ spacing: 8px; color: {p['text']}; }}
        QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid {p['border_strong']}; background: {p['input_bg']}; }}
        QCheckBox::indicator {{ border-radius: 5px; }} QRadioButton::indicator {{ border-radius: 8px; }}
        QCheckBox::indicator:checked, QRadioButton::indicator:checked {{ background: {p['accent']}; border-color: {p['accent']}; image: url("{check}"); }}
        QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {p['surface_alt']}; }}
        QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; background: {p['accent']}; border: 2px solid {p['base']}; }}
        QScrollArea {{ border: none; background: transparent; }}
        QScrollBar:vertical {{ background: transparent; width: 8px; margin: 6px 2px 6px 0; }}
        QScrollBar::handle:vertical {{ background: {p['scrollbar']}; min-height: 36px; border-radius: 4px; }}
        QScrollBar::handle:vertical:hover {{ background: {p['scrollbar_hover']}; }}
        QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 0 6px 2px 6px; }}
        QScrollBar::handle:horizontal {{ background: {p['scrollbar']}; min-width: 36px; border-radius: 4px; }}
        QScrollBar::handle:horizontal:hover {{ background: {p['scrollbar_hover']}; }}
        QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ border: none; background: transparent; width: 0; height: 0; }}
        QTabWidget::pane {{ background: {p['surface']}; border: 1px solid {p['border_default']}; border-radius: 16px; top: -1px; }}
        QTabBar::tab {{ color: {p['tab_text']}; padding: 10px 14px; background: transparent; border: none; margin-right: 4px; }}
        QTabBar::tab:hover {{ color: {p['text']}; }} QTabBar::tab:selected {{ color: {p['tab_active_text']}; background: {p['accent_soft']}; border-radius: 8px; }}
        QMenu {{ background: {p['surface_elevated']}; color: {p['text']}; border: 1px solid {p['border_default']}; border-radius: 10px; padding: 5px; }}
        QMenu::item {{ padding: 8px 28px 8px 12px; border-radius: 6px; }} QMenu::item:selected {{ background: {p['surface_alt']}; }}
        QMenu::separator {{ height: 1px; background: {p['border_subtle']}; margin: 5px 8px; }}
        QToolTip {{ background: {p['surface_elevated']}; color: {p['text']}; border: 1px solid {p['border_default']}; border-radius: 6px; padding: 5px 8px; }}
        QSplitter::handle {{ background: transparent; }} QSplitter::handle:hover {{ background: {p['border_default']}; }}
        QStatusBar {{ background: {p['status_bg']}; color: {p['muted']}; border-top: 1px solid {p['border_subtle']}; }}
    """
