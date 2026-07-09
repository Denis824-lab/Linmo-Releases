"""Quick-translate: всплывающее окно с переводом буфера обмена.

Глобальная горячая клавиша → читаем буфер → переводим → показываем попап.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from lingo.core.translate_providers import DEFAULT_PROVIDER
from lingo.i18n import t
from lingo.ui.theme import get_palette
from lingo.ui.widgets import AppButton


class QuickTranslatePopup(QFrame):
    """Компактный попап с переводом. Исчезает через 5 сек или по клику."""

    closed = Signal()

    AUTO_HIDE_MS = 5000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._drag_offset = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.card = QFrame()
        self.card.setObjectName("qt_card")
        outer.addWidget(self.card)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(20, 16, 16, 16)
        card_layout.setSpacing(8)

        header = QHBoxLayout()
        self.title = QLabel("Перевод")
        self.title.setObjectName("qt_title")
        close_btn = AppButton("\u2715", "danger")
        close_btn.setObjectName("qt_close")
        close_btn.setFixedSize(28, 28)
        close_btn.clicked.connect(self._close)
        header.addWidget(self.title)
        header.addStretch(1)
        header.addWidget(close_btn)
        card_layout.addLayout(header)

        self.original_label = QLabel("")
        self.original_label.setWordWrap(True)
        self.original_label.setObjectName("qt_original")
        card_layout.addWidget(self.original_label)

        self.translated_label = QLabel("")
        self.translated_label.setWordWrap(True)
        self.translated_label.setObjectName("qt_translated")
        card_layout.addWidget(self.translated_label)

        self.status_label = QLabel("")
        self.status_label.setObjectName("qt_status")
        card_layout.addWidget(self.status_label)

        self.resize(420, 120)
        self._apply_style()
        self._move_to_cursor()

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(self.AUTO_HIDE_MS)
        self._hide_timer.timeout.connect(self._close)

    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(f"""
            QFrame#qt_card {{ background: {p["surface_elevated"]}; border: 1px solid {p["border_default"]}; border-radius: 16px; }}
            QLabel#qt_title, QLabel#qt_status {{ color: {p["muted_text"]}; font-size: 11px; }}
            QLabel#qt_original {{ color: {p["muted"]}; font-size: 13px; }}
            QLabel#qt_translated {{ color: {p["text"]}; font-size: 18px; font-weight: 700; }}
            QPushButton#qt_close {{ min-height: 0; padding: 0; color: {p["muted"]}; }}
            QPushButton#qt_close:hover {{ color: {p["danger"]}; background: rgba(224,72,72,0.12); }}
        """)

    def _move_to_cursor(self) -> None:
        screen = QGuiApplication.primaryScreen().availableGeometry()
        cursor = QCursor.pos()
        x = min(cursor.x() + 20, screen.right() - self.width() - 10)
        y = min(cursor.y() + 20, screen.bottom() - self.height() - 10)
        self.move(x, y)

    def show_with_text(self, original: str) -> None:
        """Начать перевод текста и показать попап."""
        self.original_label.setText(original)
        self.translated_label.setText("")
        self.status_label.setText(t("quick_translate.translating"))
        self.show()
        self._hide_timer.start()

        threading.Thread(
            target=self._translate_thread,
            args=(original,),
            daemon=True,
        ).start()

    def _translate_thread(self, text: str) -> None:
        try:
            result = DEFAULT_PROVIDER.translate(text, "auto", "ru")
        except Exception:
            result = "Ошибка перевода"
        QTimer.singleShot(0, lambda r=result: self._set_result(r))

    def _set_result(self, text: str) -> None:
        self.translated_label.setText(text)
        self.status_label.setText("")

    def _close(self) -> None:
        self._hide_timer.stop()
        self.hide()
        self.closed.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
