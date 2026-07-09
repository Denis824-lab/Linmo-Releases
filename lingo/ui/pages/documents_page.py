"""Страница «Документы» — перевод Word/PDF с сохранением форматирования."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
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

    def __init__(self, input_path: str, output_path: str, source: str, target: str, provider, parent=None):
        super().__init__(parent)
        self._input = input_path
        self._output = output_path
        self._source = source
        self._target = target
        self._provider = provider

    def run(self):
        try:
            translator = get_translator_for_file(self._input)
            if not translator:
                self.error.emit(t("documents.unsupported"))
                return
            result = translator.translate_file(self._input, self._output, self._source, self._target, self._provider)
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
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        title = QLabel(t("documents.title"))
        title.setObjectName("page_title")
        layout.addWidget(title)

        subtitle = QLabel(t("documents.subtitle"))
        subtitle.setObjectName("page_subtitle")
        layout.addWidget(subtitle)

        drop_frame = QFrame()
        drop_frame.setObjectName("drop_frame")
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

        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)

        self._select_btn = QPushButton(t("documents.select_file"))
        self._select_btn.setObjectName("primary_btn")
        self._select_btn.setFixedHeight(38)
        self._select_btn.clicked.connect(self._select_file)
        btn_row.addWidget(self._select_btn)

        btn_row.addStretch(1)

        src_label = QLabel(t("documents.source_lang"))
        src_label.setObjectName("field_label")
        btn_row.addWidget(src_label)

        self._src_combo = QComboBox()
        self._src_combo.setObjectName("lang_combo")
        self._src_combo.setFixedWidth(130)
        for code, name in _LANGUAGES:
            self._src_combo.addItem(name, code)
        btn_row.addWidget(self._src_combo)

        tgt_label = QLabel(t("documents.target_lang"))
        tgt_label.setObjectName("field_label")
        btn_row.addWidget(tgt_label)

        self._tgt_combo = QComboBox()
        self._tgt_combo.setObjectName("lang_combo")
        self._tgt_combo.setFixedWidth(130)
        for code, name in _LANGUAGES:
            if code != "auto":
                self._tgt_combo.addItem(name, code)
        self._tgt_combo.setCurrentIndex(0)
        btn_row.addWidget(self._tgt_combo)

        layout.addLayout(btn_row)

        self._translate_btn = QPushButton(t("documents.translate_btn"))
        self._translate_btn.setObjectName("primary_btn_large")
        self._translate_btn.setFixedHeight(44)
        self._translate_btn.setEnabled(False)
        self._translate_btn.clicked.connect(self._translate)
        layout.addWidget(self._translate_btn)

        self._status_label = QLabel("")
        self._status_label.setObjectName("status_label")
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._status_label)

        layout.addStretch(1)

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
        output_path = f"{base}_translated{ext}"

        self._translate_btn.setEnabled(False)
        self._status_label.setText(t("documents.translating"))

        self._worker = _TranslateDocWorker(self._file_path, output_path, src, tgt, provider, self)
        self._worker.finished.connect(self._on_done)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _on_done(self, path: str) -> None:
        self._translate_btn.setEnabled(True)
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
        self._status_label.setText(t("documents.error"))
        QMessageBox.warning(self, t("common.error"), f"{t('documents.error')}: {msg}")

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
            QFrame#drop_frame {{
                background: {p["surface_elevated"]};
                border: 1px dashed {p["border_strong"]};
                border-radius: 18px;
            }}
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
