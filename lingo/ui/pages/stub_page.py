"""Заглушка для секций, которые ещё не реализованы.

Показывает иконку и подпись секции с пояснением, что страница в работе.
Используется на этапе 1.1, пока реальные страницы (субтитры, скриншот,
история, настройки, аккаунт) не написаны.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from lingo.i18n import t


class StubPage(QWidget):
    """Простая страница «Скоро» с заголовком и подсказкой."""

    def __init__(
        self,
        title: str,
        icon: str = "",
        hint: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("stub_page")
        if hint is None:
            hint = t("settings.placeholder_hint")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 40, 40, 40)
        layout.setSpacing(12)
        layout.addStretch(1)

        if icon:
            icon_label = QLabel(icon, self)
            icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            icon_label.setStyleSheet("font-size: 64px; color: #5d6470;")
            layout.addWidget(icon_label)

        title_label = QLabel(title, self)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setStyleSheet(
            "font-size: 22px; font-weight: 600; color: #cdd2db;"
        )
        layout.addWidget(title_label)

        hint_label = QLabel(hint, self)
        hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint_label.setWordWrap(True)
        hint_label.setStyleSheet("font-size: 13px; color: #888f9a;")
        layout.addWidget(hint_label)

        layout.addStretch(2)
