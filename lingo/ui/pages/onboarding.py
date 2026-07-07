"""Onboarding — туриал при первом запуске.

Модальный QDialog с экранами-шагами, объясняющий основные фичи.
Кнопки «Далее»/«Назад»/«Пропустить»/«Начать».
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from lingo.i18n import t
from lingo.ui.theme import get_palette

_STEPS = [
    ("translator.title", "app_name", "onboarding.step_translator_title", "onboarding.step_translator_desc"),
    ("subtitles.title", "📺", "onboarding.step_subtitles_title", "onboarding.step_subtitles_desc"),
    ("mini.title", "📎", "onboarding.step_mini_title", "onboarding.step_mini_desc"),
    ("quick_translate.title", "⚡", "onboarding.step_quick_title", "onboarding.step_quick_desc"),
    ("settings.tab_hotkeys", "⌨", "onboarding.step_hotkeys_title", "onboarding.step_hotkeys_desc"),
    ("settings.tab_appearance", "🎨", "onboarding.step_theme_title", "onboarding.step_theme_desc"),
    ("onboarding.step_done_title", "✅", "onboarding.step_done_title", "onboarding.step_done_desc"),
]


class OnboardingDialog(QDialog):
    """Модальный диалог-туриал при первом запуске."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(t("app_name"))
        self.setModal(True)
        self.resize(480, 360)

        self._step = 0
        self._pages: list[QWidget] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 24)
        root.setSpacing(16)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        for _icon, _icon_char, title_key, desc_key in _STEPS:
            page = self._build_step(t(title_key), t(desc_key))
            self._pages.append(page)
            self.stack.addWidget(page)

        nav = QHBoxLayout()
        nav.setSpacing(8)

        self.skip_btn = QPushButton(t("onboarding.skip"))
        self.skip_btn.clicked.connect(self.accept)
        nav.addWidget(self.skip_btn)

        nav.addStretch(1)

        self.back_btn = QPushButton(t("onboarding.back"))
        self.back_btn.clicked.connect(self._prev)
        nav.addWidget(self.back_btn)

        self.next_btn = QPushButton(t("onboarding.next"))
        self.next_btn.clicked.connect(self._next)
        nav.addWidget(self.next_btn)

        root.addLayout(nav)
        self._update_nav()
        self._apply_style()

    def _build_step(self, title: str, description: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addStretch(1)

        title_label = QLabel(title)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setObjectName("onboarding_title")
        layout.addWidget(title_label)

        desc_label = QLabel(description)
        desc_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc_label.setWordWrap(True)
        desc_label.setObjectName("onboarding_desc")
        layout.addWidget(desc_label)

        layout.addStretch(2)
        return page

    def _next(self) -> None:
        if self._step < len(_STEPS) - 1:
            self._step += 1
            self.stack.setCurrentIndex(self._step)
            self._update_nav()

    def _prev(self) -> None:
        if self._step > 0:
            self._step -= 1
            self.stack.setCurrentIndex(self._step)
            self._update_nav()

    def _update_nav(self) -> None:
        is_last = self._step >= len(_STEPS) - 1
        self.back_btn.setVisible(self._step > 0)
        self.skip_btn.setVisible(not is_last)
        self.next_btn.setText(
            t("onboarding.start") if is_last else t("onboarding.next")
        )
        if is_last:
            self.next_btn.clicked.disconnect()
            self.next_btn.clicked.connect(self._finish)

    def _finish(self) -> None:
        from PySide6.QtCore import QSettings
        _s = QSettings("Lingo", "Lingo")
        _s.setValue("onboarding_done", True)
        self.accept()

    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(f"""
            QDialog {{ background: {p['base']}; }}
            QLabel#onboarding_title {{
                font-size: 20px; font-weight: 600; color: {p['text']};
            }}
            QLabel#onboarding_desc {{
                font-size: 13px; color: {p['muted']};
            }}
            QPushButton {{
                background: {p['btn_bg']}; color: {p['text']};
                padding: 8px 18px; border: none; border-radius: 6px;
                font-size: 13px;
            }}
            QPushButton:hover {{ background: {p['btn_hover']}; }}
        """)
