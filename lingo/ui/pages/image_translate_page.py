"""Image translation page with redesigned Fluent/Material UI."""

from __future__ import annotations

import os
import tempfile

from PIL import Image
from PySide6.QtCore import QObject, QPropertyAnimation, QRunnable, QThreadPool, Qt, Signal, QSize, QEasingCurve, QTimer
from PySide6.QtGui import QColor, QDragEnterEvent, QDragLeaveEvent, QDropEvent, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

import translator_core as core
from lingo.core.image_translator import (
    IMAGE_TRANSLATION_PIPELINE_VERSION,
    ImageTranslationOptions,
    translate_image_file,
)
from lingo.core.translate_providers import DEFAULT_PROVIDER
from lingo.i18n import t
from lingo.ui.theme import get_palette

_LANGUAGES = [
    ("auto", "Auto"),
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


def _language_items(include_auto: bool) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if include_auto:
        items.append((core.AUTO_CODE, core.AUTO_LABEL))
    items.extend((code, name) for name, code in core.LANGUAGES.items())
    return items


def _pil_to_qpixmap(image: Image.Image) -> QPixmap:
    rgba = image.convert("RGBA")
    qimage = QImage(
        rgba.tobytes("raw", "RGBA"),
        rgba.width,
        rgba.height,
        QImage.Format.Format_RGBA8888,
    )
    return QPixmap.fromImage(qimage.copy())


def _qimage_to_pil(image: QImage) -> Image.Image:
    converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
    ptr = converted.bits()
    ptr.setsize(converted.width() * converted.height() * 4)
    return Image.frombytes(
        "RGBA",
        (converted.width(), converted.height()),
        bytes(ptr),
        "raw",
        "RGBA",
    )


def _ocr_engine_label(engine: str) -> str:
    return {
        "windows_ocr": "Windows OCR",
        "tesseract": "Tesseract",
        "easyocr": "EasyOCR",
        "legacy_text_ocr": "Legacy OCR",
        "fallback_fixture": "Fallback fixture",
        "none": "N/A",
    }.get(engine or "none", engine)


class _WorkerSignals(QObject):
    progress = Signal(str)
    finished = Signal(object)
    failed = Signal(str)


class ImageTranslateWorker(QRunnable):
    def __init__(
        self,
        input_path: str,
        source_lang: str,
        target_lang: str,
        provider,
        debug: bool = False,
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.provider = provider
        self.debug = debug
        self.signals = _WorkerSignals()

    def run(self) -> None:
        try:
            options = ImageTranslationOptions(
                debug=self.debug,
                status_callback=self.signals.progress.emit,
            )
            result = translate_image_file(
                self.input_path,
                source_lang=self.source_lang,
                target_lang=self.target_lang,
                provider=self.provider,
                options=options,
            )
            self.signals.finished.emit(result)
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class CardFrame(QFrame):
    """Base card with shadow and rounded corners."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("card_frame")
        self._setup_shadow()

    def _setup_shadow(self) -> None:
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(12)
        shadow.setXOffset(0)
        shadow.setYOffset(2)
        shadow.setColor(QColor(0, 0, 0, 40))
        self.setGraphicsEffect(shadow)


class DropZone(CardFrame):
    """Drag-and-drop zone with animated border."""

    file_dropped = Signal(str)
    image_dropped = Signal(QImage)

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("drop_zone")
        self.setAcceptDrops(True)
        self._drag_active = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        title_label = QLabel(title)
        title_label.setObjectName("card_title")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title_label)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()
            self._set_drag_active(True)

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_drag_active(False)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_drag_active(False)
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                local = url.toLocalFile()
                if local:
                    self.file_dropped.emit(local)
                    event.acceptProposedAction()
                    return
        if event.mimeData().hasImage():
            qimage = event.mimeData().imageData()
            if isinstance(qimage, QImage):
                self.image_dropped.emit(qimage)
                event.acceptProposedAction()
                return
        event.ignore()

    def _set_drag_active(self, active: bool) -> None:
        if self._drag_active != active:
            self._drag_active = active
            self.setProperty("drag_active", "true" if active else "false")
            self.style().unpolish(self)
            self.style().polish(self)


class StatusIndicator(QWidget):
    """Colored dot + status text."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self._dot = QLabel()
        self._dot.setFixedSize(8, 8)
        self._dot.setObjectName("status_dot")
        layout.addWidget(self._dot)

        self._text = QLabel()
        self._text.setObjectName("status_indicator_text")
        layout.addWidget(self._text)

        self.set_status("neutral", "")

    def set_status(self, status: str, text: str) -> None:
        colors = {
            "success": "#2ecc71",
            "error": "#e74c3c",
            "neutral": "#8a929e",
        }
        color = colors.get(status, colors["neutral"])
        self._dot.setStyleSheet(f"background: {color}; border-radius: 4px;")
        self._text.setText(text)


class CollapsibleSection(QWidget):
    """Expandable section with toggle button."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(0)

        self._content = QFrame()
        self._content.setObjectName("collapsible_content")
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(12, 12, 12, 12)
        self._content_layout.setSpacing(8)
        layout.addWidget(self._content)

    def add_widget(self, widget: QWidget) -> None:
        self._content_layout.addWidget(widget)

    def toggle(self) -> None:
        self.setVisible(not self.isVisible())


class PulseButton(QPushButton):
    """Button with pulse animation during loading."""

    def __init__(self, text: str, parent=None) -> None:
        super().__init__(text, parent)
        self._pulse_animation: QPropertyAnimation | None = None

    def start_pulse(self) -> None:
        if self._pulse_animation is not None:
            return
        self._pulse_animation = QPropertyAnimation(self, b"windowOpacity")
        self._pulse_animation.setDuration(1000)
        self._pulse_animation.setStartValue(1.0)
        self._pulse_animation.setKeyValueAt(0.5, 0.7)
        self._pulse_animation.setEndValue(1.0)
        self._pulse_animation.setLoopCount(-1)
        self._pulse_animation.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._pulse_animation.start()

    def stop_pulse(self) -> None:
        if self._pulse_animation is not None:
            self._pulse_animation.stop()
            self._pulse_animation = None
        self.setWindowOpacity(1.0)


class ClickablePreviewLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class PreviewLabel(ClickablePreviewLabel):
    def __init__(self, placeholder: str, parent=None) -> None:
        super().__init__(placeholder, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setWordWrap(True)
        self._base_pixmap: QPixmap | None = None
        self._placeholder = placeholder
        self._set_placeholder()

    def _set_placeholder(self) -> None:
        self.setText(self._placeholder)
        self.setPixmap(QPixmap())

    def set_image(self, pixmap: QPixmap | None) -> None:
        self._base_pixmap = pixmap
        self._refresh()

    def _refresh(self) -> None:
        if self._base_pixmap is None or self._base_pixmap.isNull():
            self._set_placeholder()
            return
        target = self.size() - QSize(16, 16)
        scaled = self._base_pixmap.scaled(
            max(1, target.width()),
            max(1, target.height()),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setText("")
        self.setPixmap(scaled)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh()


class ImageTranslatePage(QWidget):
    def __init__(self, translator_window, parent=None) -> None:
        super().__init__(parent)
        self._translator_window = translator_window
        self._thread_pool = QThreadPool.globalInstance()
        self._input_image: Image.Image | None = None
        self._input_path: str | None = None
        self._temp_input_path: str | None = None
        self._result = None
        self._worker = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self._setup_ui()
        self._apply_style()
        self._paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        self._paste_shortcut.activated.connect(self._paste_from_clipboard)

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 24)
        root.setSpacing(20)

        header_layout = QHBoxLayout()
        header_layout.setSpacing(12)

        title_icon = QLabel("🖥")
        title_icon.setObjectName("title_icon")
        header_layout.addWidget(title_icon)

        title = QLabel(t("screen.title"))
        title.setObjectName("page_title")
        header_layout.addWidget(title)

        header_layout.addStretch()

        self._pipeline_btn = QPushButton(t("screen.about_pipeline"))
        self._pipeline_btn.setObjectName("ghost_btn")
        self._pipeline_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pipeline_btn.clicked.connect(self._show_pipeline_info)
        header_layout.addWidget(self._pipeline_btn)

        root.addLayout(header_layout)

        subtitle = QLabel(t("screen.subtitle"))
        subtitle.setObjectName("page_subtitle")
        root.addWidget(subtitle)

        preview_row = QHBoxLayout()
        preview_row.setSpacing(16)

        self._original_zone = DropZone(t("screen.original"))
        self._original_zone.file_dropped.connect(self._load_image_from_path)
        self._original_zone.image_dropped.connect(self._on_zone_image_dropped)
        self._original_preview = PreviewLabel(t("screen.drop_hint"), self._original_zone)
        self._original_zone.layout().addWidget(self._original_preview)
        preview_row.addWidget(self._original_zone, 1)

        self._result_card = CardFrame()
        result_layout = QVBoxLayout(self._result_card)
        result_layout.setContentsMargins(12, 12, 12, 12)
        result_layout.setSpacing(8)

        result_title = QLabel(t("screen.result"))
        result_title.setObjectName("card_title")
        result_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        result_layout.addWidget(result_title)

        self._result_preview = PreviewLabel(t("screen.click_to_open_result"), self._result_card)
        self._result_preview.clicked.connect(self._show_result_fullscreen)
        result_layout.addWidget(self._result_preview)
        preview_row.addWidget(self._result_card, 1)

        root.addLayout(preview_row, 1)

        controls_card = CardFrame()
        controls_layout = QHBoxLayout(controls_card)
        controls_layout.setContentsMargins(16, 12, 16, 12)
        controls_layout.setSpacing(12)

        file_group = QHBoxLayout()
        file_group.setSpacing(8)

        self._select_btn = QPushButton(t("screen.select_screenshot"))
        self._select_btn.setObjectName("primary_btn")
        self._select_btn.setFixedHeight(36)
        self._select_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._select_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._select_btn.clicked.connect(self._choose_file)
        file_group.addWidget(self._select_btn)

        self._paste_btn = QPushButton(t("screen.paste"))
        self._paste_btn.setObjectName("secondary_btn")
        self._paste_btn.setFixedHeight(36)
        self._paste_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._paste_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._paste_btn.clicked.connect(self._paste_from_clipboard)
        file_group.addWidget(self._paste_btn)

        self._save_btn = QPushButton(t("screen.save_result"))
        self._save_btn.setObjectName("secondary_btn")
        self._save_btn.setFixedHeight(36)
        self._save_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._save_btn.setEnabled(False)
        self._save_btn.clicked.connect(self._save_result)
        file_group.addWidget(self._save_btn)

        controls_layout.addLayout(file_group, 3)

        controls_layout.addSpacing(16)

        lang_group = QHBoxLayout()
        lang_group.setSpacing(8)

        self._src_combo = QComboBox()
        self._src_combo.setObjectName("lang_combo")
        self._src_combo.setMinimumWidth(160)
        self._src_combo.setFixedHeight(36)
        self._src_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for code, name in _language_items(include_auto=True):
            self._src_combo.addItem(name, code)
        lang_group.addWidget(self._src_combo)

        arrow_label = QLabel("→")
        arrow_label.setObjectName("arrow_label")
        arrow_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        arrow_label.setFixedWidth(24)
        lang_group.addWidget(arrow_label)

        self._tgt_combo = QComboBox()
        self._tgt_combo.setObjectName("lang_combo")
        self._tgt_combo.setMinimumWidth(140)
        self._tgt_combo.setFixedHeight(36)
        self._tgt_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for code, name in _language_items(include_auto=False):
            self._tgt_combo.addItem(name, code)
        target_index = self._tgt_combo.findData("ru")
        if target_index >= 0:
            self._tgt_combo.setCurrentIndex(target_index)
        lang_group.addWidget(self._tgt_combo)

        controls_layout.addLayout(lang_group, 3)

        controls_layout.addSpacing(16)

        self._translate_btn = PulseButton(t("screen.translate_btn"))
        self._translate_btn.setObjectName("accent_btn")
        self._translate_btn.setFixedHeight(42)
        self._translate_btn.setMinimumWidth(160)
        self._translate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._translate_btn.setEnabled(False)
        self._translate_btn.clicked.connect(self._translate_current)
        controls_layout.addWidget(self._translate_btn, 2)

        root.addWidget(controls_card)

        status_card = CardFrame()
        status_layout = QHBoxLayout(status_card)
        status_layout.setContentsMargins(16, 10, 16, 10)
        status_layout.setSpacing(12)

        self._engine_indicator = StatusIndicator()
        self._engine_indicator.set_status("neutral", t("screen.engine_idle"))
        status_layout.addWidget(self._engine_indicator)

        status_layout.addSpacing(16)

        self._status_label = QLabel("")
        self._status_label.setObjectName("status_text")
        status_layout.addWidget(self._status_label)

        status_layout.addStretch()

        self._debug_check = QCheckBox("Debug")
        self._debug_check.setObjectName("debug_check")
        self._debug_check.setChecked(False)
        status_layout.addWidget(self._debug_check)

        status_layout.addSpacing(8)

        self._ocr_langs_btn = QPushButton(t("screen.install_ocr_languages"))
        self._ocr_langs_btn.setObjectName("ghost_btn")
        self._ocr_langs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ocr_langs_btn.clicked.connect(self._open_ocr_languages)
        status_layout.addWidget(self._ocr_langs_btn)

        status_layout.addSpacing(8)

        self._diagnostics_btn = QPushButton(t("screen.show_details"))
        self._diagnostics_btn.setObjectName("ghost_btn")
        self._diagnostics_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._diagnostics_btn.clicked.connect(self._toggle_diagnostics)
        status_layout.addWidget(self._diagnostics_btn)

        root.addWidget(status_card)

        self._diagnostics_panel = CollapsibleSection()
        self._diagnostics_panel.hide()

        self._warning_label = QLabel("")
        self._warning_label.setObjectName("diagnostics_text")
        self._warning_label.setWordWrap(True)
        self._diagnostics_panel.add_widget(self._warning_label)

        self._engine_label = QLabel("")
        self._engine_label.setObjectName("diagnostics_text")
        self._diagnostics_panel.add_widget(self._engine_label)

        root.addWidget(self._diagnostics_panel)

    def _apply_style(self) -> None:
        p = get_palette()
        self.setStyleSheet(
            f"""
            QLabel#title_icon {{
                font-size: 24px;
            }}
            QLabel#page_title {{
                color: {p["text"]};
                font-size: 22px;
                font-weight: 700;
            }}
            QLabel#page_subtitle {{
                color: {p["muted_text"]};
                font-size: 13px;
            }}
            QFrame#card_frame {{
                background: {p["surface_elevated"]};
                border: 1px solid {p["border_subtle"]};
                border-radius: 12px;
            }}
            QFrame#drop_zone {{
                background: {p["surface_elevated"]};
                border: 1px solid {p["border_subtle"]};
                border-radius: 12px;
            }}
            QFrame#drop_zone[drag_active="true"] {{
                border: 2px solid {p["accent"]};
            }}
            QLabel#card_title {{
                color: {p["text"]};
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton#primary_btn {{
                background: {p["accent"]};
                color: white;
                border: none;
                border-radius: 8px;
                font-size: 13px;
                font-weight: 600;
                padding: 0 8px;
            }}
            QPushButton#primary_btn:hover {{
                background: {p["accent_hover"]};
            }}
            QPushButton#primary_btn:pressed {{
                background: {p["accent_pressed"]};
            }}
            QPushButton#secondary_btn {{
                background: transparent;
                color: {p["text"]};
                border: 1px solid {p["border_default"]};
                border-radius: 8px;
                font-size: 13px;
                font-weight: 500;
                padding: 0 8px;
            }}
            QPushButton#secondary_btn:hover {{
                background: {p["surface"]};
                border: 1px solid {p["accent"]};
            }}
            QPushButton#accent_btn {{
                background: {p["accent"]};
                color: white;
                border: none;
                border-radius: 10px;
                font-size: 14px;
                font-weight: 700;
                padding: 0 12px;
            }}
            QPushButton#accent_btn:hover {{
                background: {p["accent_hover"]};
            }}
            QPushButton#accent_btn:pressed {{
                background: {p["accent_pressed"]};
            }}
            QPushButton#accent_btn:disabled {{
                background: {p["surface"]};
                color: {p["muted_text"]};
            }}
            QPushButton#ghost_btn {{
                background: transparent;
                color: {p["muted_text"]};
                border: none;
                font-size: 12px;
            }}
            QPushButton#ghost_btn:hover {{
                color: {p["text"]};
            }}
            QComboBox#lang_combo {{
                background: {p["surface"]};
                color: {p["text"]};
                border: 1px solid {p["border_default"]};
                border-radius: 8px;
                padding: 0 8px;
                font-size: 13px;
            }}
            QComboBox#lang_combo:hover {{
                border: 1px solid {p["accent"]};
            }}
            QComboBox::drop-down {{
                border: none;
                width: 24px;
            }}
            QComboBox::down-arrow {{
                image: url(icons/arrow_down.svg);
                width: 12px;
                height: 12px;
            }}
            QLabel#status_text {{
                color: {p["text"]};
                font-size: 13px;
            }}
            QLabel#status_indicator_text {{
                color: {p["muted_text"]};
                font-size: 12px;
            }}
            QCheckBox#debug_check {{
                color: {p["muted_text"]};
                font-size: 11px;
            }}
            QLabel#diagnostics_text {{
                color: {p["muted_text"]};
                font-size: 11px;
            }}
            QLabel#arrow_label {{
                color: {p["muted_text"]};
                font-size: 16px;
            }}
            QFrame#collapsible_content {{
                background: {p["surface"]};
                border: 1px solid {p["border_subtle"]};
                border-radius: 8px;
            }}
            """
        )

    def _toggle_diagnostics(self) -> None:
        if self._diagnostics_panel.isVisible():
            self._diagnostics_panel.hide()
            self._diagnostics_btn.setText(t("screen.show_details"))
        else:
            self._diagnostics_panel.show()
            self._diagnostics_btn.setText(t("screen.hide_details"))

    def _show_pipeline_info(self) -> None:
        info = (
            f"Pipeline version: {IMAGE_TRANSLATION_PIPELINE_VERSION}\n\n"
            "OCR engines: Windows OCR, Tesseract, EasyOCR, Legacy OCR\n"
            "Translation: Google (free), DeepL, OpenAI (premium)\n"
            "Output: Text overlay on original image"
        )
        QMessageBox.information(self, t("screen.about_pipeline"), info)

    def _update_engine_status(self, engine: str, success: bool) -> None:
        label = _ocr_engine_label(engine)
        if success:
            self._engine_indicator.set_status("success", label)
        else:
            self._engine_indicator.set_status("error", label)

    def _set_status(self, text: str) -> None:
        self._status_label.setText(text)

    def _get_provider(self):
        provider = getattr(self._translator_window, "_translation_provider", None)
        return provider or DEFAULT_PROVIDER

    def _set_input_image(self, image: Image.Image, path: str | None = None) -> None:
        self._input_image = image.convert("RGB")
        if path is None:
            self._temp_input_path = self._save_temp_input(self._input_image)
            self._input_path = self._temp_input_path
        else:
            self._input_path = path
        self._original_preview.set_image(_pil_to_qpixmap(self._input_image))
        self._translate_btn.setEnabled(True)
        self._set_status(t("screen.done"))
        self._engine_indicator.set_status("neutral", t("screen.engine_idle"))

    def _save_temp_input(self, image: Image.Image) -> str:
        handle = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
        handle.close()
        image.save(handle.name)
        return handle.name

    def _set_result(self, result) -> None:
        self._result = result
        self._result_preview.set_image(_pil_to_qpixmap(result.output_image))
        self._save_btn.setEnabled(True)
        
        engine = getattr(result, "ocr_engine_used", "unknown")
        self._engine_label.setText(
            t("screen.engine_used", engine=_ocr_engine_label(engine))
        )
        self._update_engine_status(engine, True)
        
        warnings = [warning for warning in getattr(result, "warnings", []) if warning]
        self._warning_label.setText(
            t("screen.fallback_reason", reason=" | ".join(warnings))
            if warnings
            else ""
        )
        self._set_status(
            t(
                "screen.done_with_pipeline",
                version=getattr(result, "pipeline_version", IMAGE_TRANSLATION_PIPELINE_VERSION),
            )
        )
        if result.debug_dir:
            self._set_status(t("screen.debug_saved", path=result.debug_dir))

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            t("translator.choose_image_title"),
            "",
            t("translator.image_filter"),
        )
        if not path:
            return
        self._load_image_from_path(path, auto_translate=True)

    def _load_image_from_path(self, path: str, auto_translate: bool = False) -> None:
        try:
            with Image.open(path) as opened:
                image = opened.convert("RGB")
        except Exception as exc:
            QMessageBox.warning(self, t("screen.title"), t("screen.open_error", error=exc))
            return
        self._set_input_image(image, path)
        self._result = None
        self._result_preview.set_image(None)
        self._save_btn.setEnabled(False)
        self._engine_label.setText("")
        self._warning_label.setText("")
        self._engine_indicator.set_status("neutral", t("screen.engine_idle"))
        if auto_translate:
            QTimer.singleShot(0, self._translate_current)

    def _paste_from_clipboard(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard.mimeData().hasImage():
            qimage = clipboard.image()
            if qimage.isNull():
                QMessageBox.information(self, t("screen.title"), t("screen.clipboard_empty"))
                return
            self._set_input_image(_qimage_to_pil(qimage))
            self._result = None
            self._result_preview.set_image(None)
            self._save_btn.setEnabled(False)
            self._engine_label.setText("")
            self._warning_label.setText("")
            self._engine_indicator.set_status("neutral", t("screen.engine_idle"))
            QTimer.singleShot(0, self._translate_current)
            return
        if clipboard.mimeData().hasUrls():
            urls = clipboard.mimeData().urls()
            if urls:
                local = urls[0].toLocalFile()
                if local:
                    self._load_image_from_path(local, auto_translate=True)
                    return
        QMessageBox.information(self, t("screen.title"), t("screen.clipboard_empty"))

    def _translate_current(self) -> None:
        if self._input_image is None or self._input_path is None:
            QMessageBox.information(self, t("screen.title"), t("screen.clipboard_empty"))
            return

        self._toggle_busy(True)
        self._set_status(t("screen.translating"))
        self._engine_indicator.set_status("neutral", t("screen.translating"))
        worker = ImageTranslateWorker(
            self._input_path,
            self._src_combo.currentData(),
            self._tgt_combo.currentData(),
            self._get_provider(),
            debug=self._debug_check.isChecked(),
        )
        worker.signals.progress.connect(self._set_status)
        worker.signals.finished.connect(self._on_translation_finished)
        worker.signals.failed.connect(self._on_translation_failed)
        self._worker = worker
        self._thread_pool.start(worker)

    def _on_translation_finished(self, result) -> None:
        self._toggle_busy(False)
        self._set_result(result)

    def _on_translation_failed(self, message: str) -> None:
        self._toggle_busy(False)
        self._set_status(message)
        self._warning_label.setText(t("screen.fallback_reason", reason=message))
        self._update_engine_status("none", False)
        QMessageBox.warning(self, t("screen.title"), message)

    def _toggle_busy(self, busy: bool) -> None:
        self._select_btn.setEnabled(not busy)
        self._paste_btn.setEnabled(not busy)
        self._translate_btn.setEnabled(not busy and self._input_image is not None)
        self._save_btn.setEnabled(not busy and self._result is not None)
        self._ocr_langs_btn.setEnabled(not busy)
        self._debug_check.setEnabled(not busy)
        self._src_combo.setEnabled(not busy)
        self._tgt_combo.setEnabled(not busy)
        
        if busy:
            self._translate_btn.start_pulse()
        else:
            self._translate_btn.stop_pulse()

    def _save_result(self) -> None:
        if self._result is None:
            return
        default_name = "translated.png"
        if self._input_path:
            base = os.path.splitext(os.path.basename(self._input_path))[0]
            default_name = f"{base}_translated.png"
        path, _ = QFileDialog.getSaveFileName(
            self,
            t("screen.save_result"),
            default_name,
            "PNG (*.png)",
        )
        if not path:
            return
        try:
            self._result.output_image.save(path)
            self._set_status(t("screen.saved_to", path=path))
        except Exception as exc:
            QMessageBox.warning(self, t("screen.save_error"), str(exc))

    def _show_result_fullscreen(self) -> None:
        if self._result is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(t("screen.result"))
        dialog.resize(900, 760)
        layout = QVBoxLayout(dialog)
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setPixmap(_pil_to_qpixmap(self._result.output_image))
        scroll.setWidget(label)
        layout.addWidget(scroll)
        dialog.exec()

    def _on_zone_image_dropped(self, qimage: QImage) -> None:
        self._set_input_image(_qimage_to_pil(qimage))
        QTimer.singleShot(0, self._translate_current)

    def _open_ocr_languages(self) -> None:
        opener = getattr(self._translator_window, "open_language_dialog", None)
        if callable(opener):
            opener()
            return
        QMessageBox.information(self, t("screen.title"), t("screen.open_ocr_languages_unavailable"))

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Paste):
            self._paste_from_clipboard()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                local = url.toLocalFile()
                if local:
                    self._load_image_from_path(local, auto_translate=True)
                    event.acceptProposedAction()
                    return
        if event.mimeData().hasImage():
            qimage = event.mimeData().imageData()
            if isinstance(qimage, QImage):
                self._set_input_image(_qimage_to_pil(qimage))
                event.acceptProposedAction()
                QTimer.singleShot(0, self._translate_current)
                return
        event.ignore()