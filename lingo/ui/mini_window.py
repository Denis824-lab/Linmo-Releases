"""Компактное окно переводчика «всегда сверху» (mini-режим).

Лёгкое окошко с полями ввода/вывода и кнопкой «Перевести».
Использует ту же логику перевода, что и `TranslatorWindow`, но
без визуальных карточек, меню и прочего — только самое необходимое.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QTimer, QThreadPool, Signal
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

import translator_core as core
from lingo.i18n import t
from lingo.ui.theme import get_palette
from lingo.ui.widgets import AppButton, AppComboBox


class _TranslateTask:
    """Фоновый перевод для mini-окна."""

    def __init__(self, text: str, source: str, target: str):
        self.text = text
        self.source = source
        self.target = target
        self.result = ""
        self.error = ""

    def run(self) -> None:
        try:
            self.result = core.translate(self.text, self.source, self.target)
        except Exception as exc:
            self.error = str(exc)


class MiniWindow(QMainWindow):
    """Компактный плавающий переводчик «всегда сверху»."""

    closed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Lingo Mini")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(380, 260)
        self._drag_pos = None

        self.pool = QThreadPool.globalInstance()

        central = QWidget()
        central.setObjectName("mini_central")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(8)

        lang_row = QHBoxLayout()
        lang_row.setSpacing(6)
        self.source_lang = AppComboBox()
        self.source_lang.addItem(core.AUTO_LABEL, core.AUTO_CODE)
        for name, code in core.LANGUAGES.items():
            self.source_lang.addItem(name, code)
        self.source_lang.setFixedHeight(34)

        self.swap_btn = AppButton("⇄", "ghost")
        self.swap_btn.setFixedSize(34, 34)
        self.swap_btn.clicked.connect(self._swap)

        self.target_lang = AppComboBox()
        for name, code in core.LANGUAGES.items():
            self.target_lang.addItem(name, code)
        self.target_lang.setCurrentText("Русский")
        self.target_lang.setFixedHeight(34)

        lang_row.addWidget(self.source_lang, 1)
        lang_row.addWidget(self.swap_btn)
        lang_row.addWidget(self.target_lang, 1)
        root.addLayout(lang_row)

        self.input_edit = QPlainTextEdit()
        self.input_edit.setPlaceholderText(t("mini.input_placeholder"))
        self.input_edit.setMaximumHeight(70)
        self.input_edit.setTabChangesFocus(True)
        root.addWidget(self.input_edit)

        self.output_edit = QPlainTextEdit()
        self.output_edit.setReadOnly(True)
        self.output_edit.setPlaceholderText(t("mini.output_placeholder"))
        self.output_edit.setMaximumHeight(70)
        root.addWidget(self.output_edit)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.translate_btn = AppButton(t("mini.translate_btn"), "primary")
        self.translate_btn.setObjectName("mini_translate_btn")
        self.translate_btn.clicked.connect(self._translate)
        btn_row.addWidget(self.translate_btn)
        root.addLayout(btn_row)

        self.source_lang.currentIndexChanged.connect(self._auto_translate)
        self.target_lang.currentIndexChanged.connect(self._auto_translate)
        self.input_edit.textChanged.connect(self._schedule_translate)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(500)
        self._debounce.timeout.connect(self._translate)

        self._apply_theme()

    def _swap(self) -> None:
        src = self.source_lang.currentData()
        tgt = self.target_lang.currentData()
        idx_src = self.source_lang.findData(tgt)
        idx_tgt = self.target_lang.findData(src)
        if idx_src >= 0:
            self.source_lang.setCurrentIndex(idx_src)
        if idx_tgt >= 0:
            self.target_lang.setCurrentIndex(idx_tgt)

    def _schedule_translate(self) -> None:
        if self.input_edit.toPlainText().strip():
            self._debounce.start()

    def _auto_translate(self) -> None:
        if self.input_edit.toPlainText().strip():
            self._translate()

    def _translate(self) -> None:
        text = self.input_edit.toPlainText().strip()
        if not text:
            self.output_edit.setPlainText("")
            return
        self.translate_btn.setEnabled(False)
        task = _TranslateTask(
            text,
            self.source_lang.currentData(),
            self.target_lang.currentData(),
        )

        def _run():
            task.run()
            QTimer.singleShot(0, lambda: self._on_result(task))

        threading.Thread(target=_run, daemon=True).start()

    def _on_result(self, task: _TranslateTask) -> None:
        self.translate_btn.setEnabled(True)
        if task.error:
            self.output_edit.setPlainText(t("mini.error_prefix") + task.error)
        else:
            self.output_edit.setPlainText(task.result)

    def _apply_theme(self) -> None:
        p = get_palette()
        self.setStyleSheet(
            f"""
            QWidget#mini_central {{
                background: {p["card"]};
                border: 1px solid {p["card_border"]};
                border-radius: 16px;
            }}
            QLabel {{ color: {p["text"]}; background: transparent; }}
            QComboBox {{
                background: {p["btn_bg"]}; color: {p["text"]};
                padding: 4px 28px 4px 8px; border-radius: 8px; border: 1px solid {p["input_border"]};
                font-size: 11px;
            }}
            QComboBox QAbstractItemView {{
                background: {p["base"]}; color: {p["text"]};
                selection-background-color: {p["btn_hover"]};
            }}
            QPlainTextEdit {{
                background: {p["edit_bg"]}; color: {p["text"]};
                border: 1px solid {p["input_border"]}; border-radius: 10px;
                padding: 8px; font-size: 12px;
            }}
            QPushButton {{
                background: {p["btn_bg"]}; color: {p["text"]};
                border: 1px solid {p["border_default"]}; border-radius: 8px; padding: 5px 14px;
            }}
            QPushButton:hover {{ background: {p["btn_hover"]}; }}
            QPushButton#mini_translate_btn {{
                background: {p["accent"]}; color: white; font-weight: 700; border-color: {p["accent"]};
            }}
            QPushButton#mini_translate_btn:hover {{ background: {p["accent_hover"]}; }}
            QPushButton:disabled {{ opacity: 0.6; }}
            """
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None

    def closeEvent(self, event: QCloseEvent) -> None:
        self.closed.emit()
        super().closeEvent(event)
