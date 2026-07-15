"""Страница «Документы» — перевод Word/PDF с сохранением форматирования."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, QThread, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from lingo.core.doc_translator import get_translator_for_file
from lingo.core.history import add_document_entry
from lingo.core.logging import get_logger
from lingo.i18n import t
from lingo.ui.theme import get_palette
from lingo.ui.widgets import AppButton, AppComboBox, VectorDropFrame

logger = get_logger(__name__)

_LANGUAGES = [
    ("auto", "Авто"),
    ("ru", "Русский"),
    ("en", "English"),
    ("de", "Deutsch"),
    ("fr", "Français"),
    ("es", "Español"),
    ("zh", "中文"),
    ("ja", "日本語"),
    ("ko", "한국어"),
    ("pt", "Português"),
    ("it", "Italiano"),
]


class _TranslateDocWorker(QThread):
    finished = Signal(str)
    error = Signal(str)
    progress = Signal(int, int, str)

    def __init__(self, input_path: str, output_path: str, source: str, target: str, provider, parent=None):
        super().__init__(parent)
        self._input = input_path
        self._output = output_path
        self._source = source
        self._target = target
        self._provider = provider
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self):
        try:
            translator = get_translator_for_file(self._input)
            if not translator:
                self.error.emit(t("documents.unsupported"))
                return
            result = translator.translate_file(
                self._input, self._output, self._source, self._target, self._provider,
                progress=lambda done, total, kind: self.progress.emit(done, total, kind),
                is_cancelled=lambda: self._cancelled,
            )
            self.finished.emit(result)
        except Exception as e:
            logger.error("Doc translation error: %s", e)
            self.error.emit(str(e))


class DocumentsPage(QWidget):
    def __init__(self, translator_window, parent=None) -> None:
        super().__init__(parent)
        self._translator_window = translator_window
        self._file_path: str | None = None
        self._worker: _TranslateDocWorker | None = None
        self._last_source = "auto"
        self._last_target = "ru"
        self._setup_ui()
        self._apply_style()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 32, 32, 32)
        layout.setSpacing(16)

        title = QLabel(t("documents.title"))
        title.setObjectName("page_title")
        layout.addWidget(title)

        subtitle = QLabel(t("documents.subtitle"))
        subtitle.setObjectName("page_subtitle")
        layout.addWidget(subtitle)

        drop_frame = VectorDropFrame()
        drop_frame.setFixedHeight(160)
        drop_frame.setAcceptDrops(True)
        drop_frame.dragEnterEvent = self._drag_enter_event
        drop_frame.dropEvent = self._drop_event

        drop_layout = QVBoxLayout(drop_frame)
        drop_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._drop_label = QLabel(t("documents.drag_hint"))
        self._drop_label.setObjectName("drop_label")
        self._drop_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_layout.addWidget(self._drop_label)

        self._file_label = QLabel("")
        self._file_label.setObjectName("file_label")
        self._file_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._file_label.setVisible(False)
        drop_layout.addWidget(self._file_label)

        layout.addWidget(drop_frame)

        self._actions_layout = QGridLayout()
        btn_row = self._actions_layout
        btn_row.setSpacing(12)

        self._select_btn = AppButton(t("documents.select_file"), "secondary")
        self._select_btn.setObjectName("primary_btn")
        self._select_btn.setFixedHeight(38)
        self._select_btn.clicked.connect(self._select_file)
        btn_row.addWidget(self._select_btn, 0, 0)

        self._src_label = QLabel(t("documents.source_lang"))
        self._src_label.setObjectName("field_label")
        btn_row.addWidget(self._src_label, 0, 1)

        self._src_combo = AppComboBox()
        self._src_combo.setObjectName("lang_combo")
        self._src_combo.setMinimumWidth(100)
        self._src_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for code, name in _LANGUAGES:
            self._src_combo.addItem(name, code)
        btn_row.addWidget(self._src_combo, 0, 2)

        self._tgt_label = QLabel(t("documents.target_lang"))
        self._tgt_label.setObjectName("field_label")
        btn_row.addWidget(self._tgt_label, 0, 3)

        self._tgt_combo = AppComboBox()
        self._tgt_combo.setObjectName("lang_combo")
        self._tgt_combo.setMinimumWidth(100)
        self._tgt_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for code, name in _LANGUAGES:
            if code != "auto":
                self._tgt_combo.addItem(name, code)
        self._tgt_combo.setCurrentIndex(0)
        btn_row.addWidget(self._tgt_combo, 0, 4)
        btn_row.setColumnStretch(2, 1)
        btn_row.setColumnStretch(4, 1)

        layout.addLayout(btn_row)

        self._translate_btn = AppButton(t("documents.translate_btn"), "primary")
        self._translate_btn.setObjectName("primary_btn_large")
        self._translate_btn.setFixedHeight(44)
        self._translate_btn.setEnabled(False)
        self._translate_btn.clicked.connect(self._translate)
        layout.addWidget(self._translate_btn)

        self._cancel_btn = AppButton("Отменить", "secondary")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.clicked.connect(self._cancel_translation)
        layout.addWidget(self._cancel_btn)

        self._status_label = QLabel("")
        self._status_label.setObjectName("status_label")
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._status_label)

        layout.addStretch(1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not hasattr(self, "_actions_layout"):
            return
        compact = self.width() < 700
        if compact:
            self._actions_layout.addWidget(self._select_btn, 0, 0, 1, 4)
            self._actions_layout.addWidget(self._src_label, 1, 0)
            self._actions_layout.addWidget(self._src_combo, 1, 1)
            self._actions_layout.addWidget(self._tgt_label, 1, 2)
            self._actions_layout.addWidget(self._tgt_combo, 1, 3)
        else:
            for column, widget in enumerate((
                self._select_btn, self._src_label, self._src_combo,
                self._tgt_label, self._tgt_combo,
            )):
                self._actions_layout.addWidget(widget, 0, column)

    def _select_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            t("documents.select_file"),
            "",
            "Документы (*.docx *.pdf);;Word (*.docx);;PDF (*.pdf);;Все файлы (*)",
        )
        if path:
            self._set_file(path)

    def _drag_enter_event(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def _drop_event(self, event) -> None:
        urls = event.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            self._set_file(path)

    def _set_file(self, path: str) -> None:
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".docx", ".pdf"):
            QMessageBox.warning(self, t("common.error"), t("documents.unsupported"))
            return

        self._file_path = path
        self._drop_label.setVisible(False)
        self._file_label.setText(os.path.basename(path))
        self._file_label.setVisible(True)
        self._translate_btn.setEnabled(True)
        self._status_label.setText("")

        self._result_actions = QWidget()
        result_layout = QHBoxLayout(self._result_actions)
        result_layout.setContentsMargins(0, 0, 0, 0)
        self._open_result_btn = AppButton("Открыть результат", "secondary")
        self._open_result_btn.clicked.connect(self._open_result)
        self._open_folder_btn = AppButton("Открыть папку", "secondary")
        self._open_folder_btn.clicked.connect(self._open_result_folder)
        result_layout.addStretch(1)
        result_layout.addWidget(self._open_result_btn)
        result_layout.addWidget(self._open_folder_btn)
        result_layout.addStretch(1)
        self._result_actions.setVisible(False)
        layout.addWidget(self._result_actions)

    def _translate(self) -> None:
        if not self._file_path:
            return

        provider = getattr(self._translator_window, "_translation_provider", None)
        if provider is None:
            from lingo.core.translate_providers import DEFAULT_PROVIDER
            provider = DEFAULT_PROVIDER

        src = self._src_combo.currentData()
        tgt = self._tgt_combo.currentData()
        self._last_source = str(src or "auto")
        self._last_target = str(tgt or "ru")

        base, ext = os.path.splitext(self._file_path)
        suggested = f"{base}_translated{ext}"
        output_path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить перевод", suggested,
            "Word (*.docx)" if ext == ".docx" else "PDF (*.pdf)",
        )
        if not output_path:
            return
        if os.path.abspath(output_path) == os.path.abspath(self._file_path):
            QMessageBox.warning(self, t("common.error"), "Исходный файл нельзя перезаписывать.")
            return
        if os.path.exists(output_path):
            answer = QMessageBox.question(self, "Lingo", "Файл результата уже существует. Заменить его?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        if ext == ".pdf":
            answer = QMessageBox.warning(
                self, "PDF beta", "Будет создан новый PDF с переведённым текстом. Исходная верстка может отличаться.",
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Ok:
                return

        self._translate_btn.setEnabled(False)
        self._cancel_btn.setVisible(True)
        self._result_actions.setVisible(False)
        self._status_label.setText(t("documents.translating"))

        self._worker = _TranslateDocWorker(self._file_path, output_path, src, tgt, provider, self)
        self._worker.finished.connect(self._on_done)
        self._worker.error.connect(self._on_error)
        self._worker.progress.connect(self._on_progress)
        self._worker.start()

    def _cancel_translation(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._cancel_btn.setEnabled(False)
            self._status_label.setText("Отменяем перевод после текущего блока…")

    def _on_progress(self, current: int, total: int, kind: str) -> None:
        self._status_label.setText(f"{t('documents.translating')} {kind}: {current}/{total}")

    def _on_done(self, path: str) -> None:
        self._translate_btn.setEnabled(True)
        self._cancel_btn.setVisible(False)
        self._cancel_btn.setEnabled(True)
        self._last_output_path = path
        self._result_actions.setVisible(True)
        self._status_label.setText(t("documents.saved_to", path=path))
        if self._file_path:
            try:
                provider = getattr(getattr(self._translator_window, "_translation_provider", None), "name", "")
                add_document_entry(
                    self._last_source,
                    self._last_target,
                    self._file_path,
                    path,
                    provider=provider,
                    input_text=os.path.basename(self._file_path),
                    output_text=os.path.basename(path),
                    meta={"extension": os.path.splitext(self._file_path)[1].lower()},
                )
            except Exception:
                logger.exception("Failed to save document history entry")
        QMessageBox.information(self, t("documents.title"), t("documents.success"))

    def _on_error(self, msg: str) -> None:
        self._translate_btn.setEnabled(True)
        self._cancel_btn.setVisible(False)
        self._cancel_btn.setEnabled(True)
        self._status_label.setText("Перевод отменён" if "отмен" in msg.lower() else t("documents.error"))
        QMessageBox.warning(self, t("common.error"), f"{t('documents.error')}: {msg}")

    def _open_result(self) -> None:
        path = getattr(self, "_last_output_path", "")
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _open_result_folder(self) -> None:
        path = getattr(self, "_last_output_path", "")
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))

    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(f"""
            QLabel#page_title {{
                color: {p["text"]};
                font-size: 22px;
                font-weight: 700;
            }}
            QLabel#page_subtitle {{
                color: {p["muted_text"]};
                font-size: 13px;
            }}
            QFrame#drop_frame {{ background: transparent; border: none; }}
            QLabel#drop_label {{
                color: {p["muted_text"]};
                font-size: 14px;
            }}
            QLabel#file_label {{
                color: {p["text"]};
                font-size: 14px;
                font-weight: 600;
            }}
            QLabel#field_label {{
                color: {p["field_label"]};
                font-size: 12px;
            }}
            QComboBox#lang_combo {{
                background: {p["input_bg"]};
                color: {p["text"]};
                border: 1px solid {p["input_border"]};
                border-radius: 12px;
                padding: 6px 10px;
                font-size: 12px;
            }}
            QComboBox#lang_combo:hover {{
                border: 1px solid {p["border_strong"]};
            }}
            QPushButton#primary_btn {{
                background: {p["surface_alt"]};
                border: 1px solid {p["border_default"]};
                color: {p["text"]};
                border-radius: 12px;
                font-size: 13px;
                font-weight: 600;
                padding: 0 20px;
            }}
            QPushButton#primary_btn:hover {{
                background: {p["btn_hover"]};
            }}
            QPushButton#primary_btn:disabled {{
                color: {p["muted_text"]};
            }}
            QPushButton#primary_btn_large {{
                background: {p["accent"]};
                color: white;
                border: 1px solid {p["accent"]};
                border-radius: 14px;
                font-size: 14px;
                font-weight: 700;
            }}
            QPushButton#primary_btn_large:hover {{
                background: {p["accent_hover"]};
                border-color: {p["accent_hover"]};
            }}
            QPushButton#primary_btn_large:disabled {{
                background: {p["surface_alt"]};
                color: {p["muted_text"]};
                border-color: {p["border_subtle"]};
            }}
            QLabel#status_label {{
                color: {p["muted_text"]};
                font-size: 12px;
            }}
        """)
