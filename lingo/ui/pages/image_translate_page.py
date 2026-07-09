"""Image translation page with redesigned Fluent/Material UI."""

from __future__ import annotations

import os
import tempfile
from math import sin, tau

from PIL import Image
from PySide6.QtCore import QObject, QPointF, QPropertyAnimation, QRunnable, QThreadPool, Qt, Signal, QSize, QEasingCurve, QTimer, QSettings
from PySide6.QtGui import QColor, QDragEnterEvent, QDragLeaveEvent, QDropEvent, QImage, QKeySequence, QPainter, QPainterPath, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import translator_core as core
from lingo.core.image_translator import (
    IMAGE_TRANSLATION_PIPELINE_VERSION,
    ImageTranslationOptions,
    translate_image_file,
)
from lingo.core.history import add_screen_entry
from lingo.core.translate_providers import DEFAULT_PROVIDER
from lingo.i18n import t
from lingo.ui.theme import get_palette
from lingo.ui.widgets import AppButton, AppComboBox, HoverCard, ToggleSwitch, VectorDropFrame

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
    data = ptr.tobytes() if hasattr(ptr, "tobytes") else bytes(ptr)
    return Image.frombytes(
        "RGBA",
        (converted.width(), converted.height()),
        data,
        "raw",
        "RGBA",
    )


def _mix_color(a: QColor, b: QColor, ratio: float) -> QColor:
    ratio = max(0.0, min(1.0, ratio))
    return QColor(
        int(a.red() + (b.red() - a.red()) * ratio),
        int(a.green() + (b.green() - a.green()) * ratio),
        int(a.blue() + (b.blue() - a.blue()) * ratio),
        int(a.alpha() + (b.alpha() - a.alpha()) * ratio),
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


class CardFrame(HoverCard):
    """Premium border-only card used by the image translation page."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("card_frame")


class DropZone(VectorDropFrame):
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
            self.update()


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


class ActivityDot(QWidget):
    """Small blinking dot used to show active translation work."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._state = "idle"
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self.setFixedSize(14, 14)

    def set_state(self, state: str) -> None:
        state = state if state in {"idle", "busy", "done", "error"} else "idle"
        if self._state == state:
            return
        self._state = state
        self._phase = 0.0
        if state == "busy":
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.08) % tau
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        palette = get_palette()
        idle = QColor(palette["muted_text"])
        busy = QColor(palette["success"])
        done = QColor(palette["success"])
        error = QColor("#e15757")

        if self._state == "busy":
            color = _mix_color(idle, busy, 0.5 + 0.5 * sin(self._phase))
            glow = QColor(color)
            glow.setAlpha(70)
            painter.setBrush(glow)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(1, 1, 12, 12)
        elif self._state == "done":
            color = done
        elif self._state == "error":
            color = error
        else:
            color = idle

        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(3, 3, 8, 8)


class InfinityLoader(QWidget):
    """Animated infinity-shaped loader."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._active = False
        self._phase = 0.0
        self._dot_count = 8
        self._timer = QTimer(self)
        self._timer.setInterval(34)
        self._timer.timeout.connect(self._tick)
        self.setFixedSize(60, 20)

    def set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        self._phase = 0.0
        if active:
            self.show()
            self._timer.start()
        else:
            self._timer.stop()
            self.hide()
        self.update()

    def _tick(self) -> None:
        self._phase = (self._phase + 0.018) % 1.0
        self.update()

    def _build_path(self) -> QPainterPath:
        w = self.width()
        h = self.height()
        path = QPainterPath()
        start = QPointF(w * 0.15, h * 0.5)
        path.moveTo(start)
        path.cubicTo(QPointF(w * 0.15, h * 0.12), QPointF(w * 0.38, h * 0.08), QPointF(w * 0.5, h * 0.5))
        path.cubicTo(QPointF(w * 0.62, h * 0.92), QPointF(w * 0.85, h * 0.88), QPointF(w * 0.85, h * 0.5))
        path.cubicTo(QPointF(w * 0.85, h * 0.12), QPointF(w * 0.62, h * 0.08), QPointF(w * 0.5, h * 0.5))
        path.cubicTo(QPointF(w * 0.38, h * 0.92), QPointF(w * 0.15, h * 0.88), start)
        return path

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        palette = get_palette()
        active = QColor(palette["success"])

        path = self._build_path()

        if not self._active:
            return

        for index in range(self._dot_count):
            t = (self._phase + index / self._dot_count) % 1.0
            point = path.pointAtPercent(t)
            fade = index / max(1, self._dot_count - 1)
            color = _mix_color(active, QColor(palette["muted_text"]), fade * 0.75)
            color.setAlpha(int(255 * (0.95 - fade * 0.55)))
            size = 5.0 - fade * 2.2
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(
                int(point.x() - size / 2),
                int(point.y() - size / 2),
                max(1, int(size)),
                max(1, int(size)),
            )


class TranslationStatusWidget(QWidget):
    """Compact status row for image translation."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self._dot = ActivityDot(self)
        layout.addWidget(self._dot)

        self._text = QLabel(t("screen.done"))
        self._text.setObjectName("activity_text")
        layout.addWidget(self._text)

        self._loader = InfinityLoader(self)
        layout.addWidget(self._loader)

        layout.addStretch(1)
        self.set_idle()

    def set_busy(self, text: str) -> None:
        self._dot.set_state("busy")
        self._loader.set_active(True)
        self._text.setText(text)

    def set_done(self, text: str) -> None:
        self._dot.set_state("done")
        self._loader.set_active(False)
        self._text.setText(text)

    def set_error(self, text: str) -> None:
        self._dot.set_state("error")
        self._loader.set_active(False)
        self._text.setText(text)

    def set_idle(self) -> None:
        self._dot.set_state("idle")
        self._loader.set_active(False)
        self._text.setText(t("translator.status_ready"))

    def set_message(self, text: str) -> None:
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


class PulseButton(AppButton):
    """Button with pulse animation during loading."""

    def __init__(self, text: str, parent=None) -> None:
        super().__init__(text, parent=parent)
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


class ZoomableImageView(QScrollArea):
    clicked = Signal()

    def __init__(self, placeholder: str, parent=None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(220, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._placeholder = placeholder
        self._base_pixmap: QPixmap | None = None
        self._zoom_multiplier = 1.0
        self._fit_mode = "contain"
        self._label = ClickablePreviewLabel()
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setWordWrap(True)
        self._label.clicked.connect(self.clicked.emit)
        self.setWidget(self._label)
        self._set_placeholder()

    def _set_placeholder(self) -> None:
        self._label.setText(self._placeholder)
        self._label.setPixmap(QPixmap())
        self._label.resize(self.viewport().size())

    def set_placeholder(self, text: str | None = None) -> None:
        if text:
            self._placeholder = text
        self._base_pixmap = None
        self._zoom_multiplier = 1.0
        self._set_placeholder()

    def pixmap(self) -> QPixmap | None:
        return self._label.pixmap()

    def set_fit_mode(self, mode: str) -> None:
        self._fit_mode = mode if mode in {"contain", "width"} else "contain"
        self._zoom_multiplier = 1.0
        self._refresh()

    def set_image(self, pixmap: QPixmap | None) -> None:
        self._base_pixmap = pixmap
        self._zoom_multiplier = 1.0
        self._refresh()

    def reset_zoom(self) -> None:
        self._zoom_multiplier = 1.0
        self._refresh()

    def _fit_scale(self) -> float:
        if self._base_pixmap is None or self._base_pixmap.isNull():
            return 1.0
        view_w = max(1, self.viewport().width() - 24)
        view_h = max(1, self.viewport().height() - 24)
        base_w = max(1, self._base_pixmap.width())
        base_h = max(1, self._base_pixmap.height())
        if self._fit_mode == "width":
            return view_w / base_w
        return min(view_w / base_w, view_h / base_h)

    def _refresh(self) -> None:
        if self._base_pixmap is None or self._base_pixmap.isNull():
            self._set_placeholder()
            return
        fit_scale = self._fit_scale()
        scale = max(0.15, min(6.0, fit_scale * self._zoom_multiplier))
        scaled = self._base_pixmap.scaled(
            max(1, int(self._base_pixmap.width() * scale)),
            max(1, int(self._base_pixmap.height() * scale)),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._label.setText("")
        self._label.setPixmap(scaled)
        self._label.resize(scaled.size())

    def wheelEvent(self, event) -> None:
        if self._base_pixmap is None or self._base_pixmap.isNull():
            super().wheelEvent(event)
            return
        angle = event.angleDelta().y()
        if angle == 0:
            super().wheelEvent(event)
            return
        self._zoom_multiplier *= 1.12 if angle > 0 else 1 / 1.12
        self._zoom_multiplier = max(0.5, min(4.5, self._zoom_multiplier))
        self._refresh()
        event.accept()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh()


class ImageTranslatePage(QWidget):
    mascot_state_requested = Signal(str)

    def __init__(self, translator_window, parent=None) -> None:
        super().__init__(parent)
        self._translator_window = translator_window
        self._thread_pool = QThreadPool.globalInstance()
        self._input_image: Image.Image | None = None
        self._input_path: str | None = None
        self._temp_input_path: str | None = None
        self._result = None
        self._worker = None
        self._progress_log: list[str] = []
        self._settings = QSettings("Lingo", "Lingo")
        self._preview_mode = str(self._settings.value("image_translate/preview_mode", "split") or "split")
        if self._preview_mode not in {"split", "single"}:
            self._preview_mode = "split"
        self._result_preview_mode = str(
            self._settings.value("image_translate/result_preview_mode", "overlay") or "overlay"
        )
        if self._result_preview_mode not in {"overlay", "reading"}:
            self._result_preview_mode = "overlay"
        self._single_preview_content = str(self._settings.value("image_translate/single_preview_content", "result") or "result")
        if self._single_preview_content not in {"original", "result", "reading"}:
            self._single_preview_content = "result"
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self._setup_ui()
        self._apply_style()
        self._apply_preview_mode()
        self._paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        self._paste_shortcut.activated.connect(self._paste_from_clipboard)

    def _setup_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setObjectName("screen_page_scroll")
        outer.addWidget(scroll)

        page = QWidget()
        scroll.setWidget(page)

        root = QVBoxLayout(page)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(16)

        header_layout = QHBoxLayout()
        header_layout.setSpacing(12)

        title_icon = QLabel("🖥")
        title_icon.setObjectName("title_icon")
        header_layout.addWidget(title_icon)

        title = QLabel(t("screen.title"))
        title.setObjectName("page_title")
        header_layout.addWidget(title)

        header_layout.addStretch()

        self._pipeline_btn = AppButton(t("screen.about_pipeline"), "ghost")
        self._pipeline_btn.setObjectName("ghost_btn")
        self._pipeline_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pipeline_btn.clicked.connect(self._show_pipeline_info)
        header_layout.addWidget(self._pipeline_btn)

        root.addLayout(header_layout)

        subtitle = QLabel(t("screen.subtitle"))
        subtitle.setObjectName("page_subtitle")
        root.addWidget(subtitle)

        # The two preview panels are already cards. A third enclosing card
        # creates doubled borders and clipped rounded corners at some DPIs.
        preview_shell = QWidget()
        preview_shell.setObjectName("preview_shell")
        preview_shell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        preview_shell_layout = QVBoxLayout(preview_shell)
        preview_shell_layout.setContentsMargins(0, 8, 0, 0)
        preview_shell_layout.setSpacing(12)

        preview_toolbar = QHBoxLayout()
        preview_toolbar.setSpacing(10)

        preview_mode_label = QLabel(t("screen.view_mode"))
        preview_mode_label.setObjectName("card_title")
        preview_toolbar.addWidget(preview_mode_label)

        self._split_mode_btn = AppButton(t("screen.view_mode_split"))
        self._split_mode_btn.setObjectName("mode_btn")
        self._split_mode_btn.setCheckable(True)
        self._split_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._split_mode_btn.clicked.connect(lambda: self._set_preview_mode("split"))
        preview_toolbar.addWidget(self._split_mode_btn)

        self._single_mode_btn = AppButton(t("screen.view_mode_single"))
        self._single_mode_btn.setObjectName("mode_btn")
        self._single_mode_btn.setCheckable(True)
        self._single_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._single_mode_btn.clicked.connect(lambda: self._set_preview_mode("single"))
        preview_toolbar.addWidget(self._single_mode_btn)

        preview_toolbar.addStretch()
        preview_shell_layout.addLayout(preview_toolbar)

        preview_row = QHBoxLayout()
        preview_row.setSpacing(0)

        self._split_preview = QSplitter(Qt.Orientation.Horizontal)
        self._split_preview.setObjectName("preview_splitter")
        self._split_preview.setChildrenCollapsible(False)
        self._split_preview.setHandleWidth(12)

        self._original_zone = DropZone(t("screen.original"))
        self._original_zone.setMinimumSize(320, 320)
        self._original_zone.file_dropped.connect(self._load_image_from_path)
        self._original_zone.image_dropped.connect(self._on_zone_image_dropped)
        self._original_preview = ZoomableImageView(t("screen.drop_hint"), self._original_zone)
        self._original_preview.clicked.connect(self._show_original_fullscreen)
        self._original_zone.layout().addWidget(self._original_preview)
        self._split_preview.addWidget(self._original_zone)

        self._result_card = CardFrame()
        self._result_card.setMinimumSize(320, 320)
        result_layout = QVBoxLayout(self._result_card)
        result_layout.setContentsMargins(12, 12, 12, 12)
        result_layout.setSpacing(8)

        result_header = QHBoxLayout()
        result_header.setSpacing(8)
        result_title = QLabel(t("screen.result"))
        result_title.setObjectName("card_title")
        result_title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        result_header.addWidget(result_title)
        result_header.addStretch(1)
        self._result_overlay_btn = AppButton(t("screen.preview_overlay"))
        self._result_overlay_btn.setObjectName("preview_tab_btn")
        self._result_overlay_btn.setCheckable(True)
        self._result_overlay_btn.clicked.connect(lambda: self._set_result_preview_mode("overlay"))
        result_header.addWidget(self._result_overlay_btn)
        self._result_reading_btn = AppButton(t("screen.preview_reading"))
        self._result_reading_btn.setObjectName("preview_tab_btn")
        self._result_reading_btn.setCheckable(True)
        self._result_reading_btn.clicked.connect(lambda: self._set_result_preview_mode("reading"))
        result_header.addWidget(self._result_reading_btn)
        result_layout.addLayout(result_header)

        self._result_stack = QStackedWidget(self._result_card)
        self._result_preview = ZoomableImageView(t("screen.click_to_open_result"), self._result_card)
        self._result_preview.clicked.connect(self._show_result_fullscreen)
        self._result_stack.addWidget(self._result_preview)
        self._reading_preview = QTextEdit(self._result_card)
        self._reading_preview.setObjectName("reading_preview")
        self._reading_preview.setReadOnly(True)
        self._reading_preview.setFrameShape(QFrame.Shape.NoFrame)
        self._reading_preview.setPlaceholderText(t("screen.reading_preview_placeholder"))
        self._reading_preview.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._result_stack.addWidget(self._reading_preview)
        result_layout.addWidget(self._result_stack)
        self._split_preview.addWidget(self._result_card)
        self._split_preview.setStretchFactor(0, 3)
        self._split_preview.setStretchFactor(1, 4)
        self._split_preview.setSizes([520, 700])
        preview_row.addWidget(self._split_preview, 1)

        self._single_preview_card = CardFrame()
        self._single_preview_card.setMinimumSize(320, 360)
        single_layout = QVBoxLayout(self._single_preview_card)
        single_layout.setContentsMargins(12, 12, 12, 12)
        single_layout.setSpacing(8)

        single_header = QHBoxLayout()
        single_header.setSpacing(8)

        self._single_original_btn = AppButton(t("screen.original"))
        self._single_original_btn.setObjectName("preview_tab_btn")
        self._single_original_btn.setCheckable(True)
        self._single_original_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._single_original_btn.clicked.connect(lambda: self._set_single_preview_content("original"))
        single_header.addWidget(self._single_original_btn)

        self._single_result_btn = AppButton(t("screen.preview_overlay"))
        self._single_result_btn.setObjectName("preview_tab_btn")
        self._single_result_btn.setCheckable(True)
        self._single_result_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._single_result_btn.clicked.connect(lambda: self._set_single_preview_content("result"))
        single_header.addWidget(self._single_result_btn)

        self._single_reading_btn = AppButton(t("screen.preview_reading"))
        self._single_reading_btn.setObjectName("preview_tab_btn")
        self._single_reading_btn.setCheckable(True)
        self._single_reading_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._single_reading_btn.clicked.connect(lambda: self._set_single_preview_content("reading"))
        single_header.addWidget(self._single_reading_btn)

        single_header.addStretch()
        single_layout.addLayout(single_header)

        self._single_stack = QStackedWidget(self._single_preview_card)
        self._single_preview = ZoomableImageView(t("screen.drop_hint"), self._single_preview_card)
        self._single_preview.clicked.connect(self._show_active_single_preview)
        self._single_stack.addWidget(self._single_preview)
        self._single_reading_preview = QTextEdit(self._single_preview_card)
        self._single_reading_preview.setObjectName("reading_preview")
        self._single_reading_preview.setReadOnly(True)
        self._single_reading_preview.setFrameShape(QFrame.Shape.NoFrame)
        self._single_reading_preview.setPlaceholderText(t("screen.reading_preview_placeholder"))
        self._single_reading_preview.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._single_stack.addWidget(self._single_reading_preview)
        single_layout.addWidget(self._single_stack)
        preview_row.addWidget(self._single_preview_card, 1)

        preview_shell_layout.addLayout(preview_row, 1)
        root.addWidget(preview_shell, 1)

        controls_card = CardFrame()
        controls_layout = QHBoxLayout(controls_card)
        controls_layout.setContentsMargins(16, 12, 16, 12)
        controls_layout.setSpacing(12)

        file_group = QHBoxLayout()
        file_group.setSpacing(8)

        self._select_btn = AppButton(t("screen.select_screenshot"), "primary")
        self._select_btn.setObjectName("primary_btn")
        self._select_btn.setFixedHeight(36)
        self._select_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._select_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._select_btn.clicked.connect(self._choose_file)
        file_group.addWidget(self._select_btn)

        self._paste_btn = AppButton(t("screen.paste"))
        self._paste_btn.setObjectName("secondary_btn")
        self._paste_btn.setFixedHeight(36)
        self._paste_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._paste_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._paste_btn.clicked.connect(self._paste_from_clipboard)
        file_group.addWidget(self._paste_btn)

        self._save_btn = AppButton(t("screen.save_result"))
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

        self._src_combo = AppComboBox()
        self._src_combo.setObjectName("lang_combo")
        self._src_combo.setMinimumWidth(210)
        self._src_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContentsOnFirstShow)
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

        self._tgt_combo = AppComboBox()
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
        self._translate_btn.setMinimumWidth(230)
        self._translate_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._translate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._translate_btn.setEnabled(False)
        self._translate_btn.clicked.connect(self._translate_current)
        controls_layout.addWidget(self._translate_btn, 3)

        root.addWidget(controls_card)

        status_card = CardFrame()
        status_layout = QHBoxLayout(status_card)
        status_layout.setContentsMargins(16, 10, 16, 10)
        status_layout.setSpacing(12)

        self._activity_widget = TranslationStatusWidget()
        status_layout.addWidget(self._activity_widget)

        status_layout.addStretch()

        self._debug_check = ToggleSwitch(t("screen.save_diagnostics"))
        self._debug_check.setObjectName("debug_check")
        self._debug_check.setChecked(False)
        self._debug_check.setToolTip(t("screen.save_diagnostics_hint"))
        status_layout.addWidget(self._debug_check)

        status_layout.addSpacing(8)

        self._ocr_langs_btn = AppButton(t("screen.install_ocr_languages"), "ghost")
        self._ocr_langs_btn.setObjectName("ghost_btn")
        self._ocr_langs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ocr_langs_btn.clicked.connect(self._open_ocr_languages)
        status_layout.addWidget(self._ocr_langs_btn)

        status_layout.addSpacing(8)

        self._diagnostics_btn = AppButton(t("screen.show_details"), "ghost")
        self._diagnostics_btn.setObjectName("ghost_btn")
        self._diagnostics_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._diagnostics_btn.clicked.connect(self._toggle_diagnostics)
        status_layout.addWidget(self._diagnostics_btn)

        root.addWidget(status_card)

        self._diagnostics_panel = CollapsibleSection()
        self._diagnostics_panel.hide()

        self._details_text = QTextEdit()
        self._details_text.setObjectName("technical_details")
        self._details_text.setReadOnly(True)
        self._details_text.setFrameShape(QFrame.Shape.NoFrame)
        self._details_text.setAcceptRichText(False)
        self._details_text.setPlaceholderText(t("screen.show_details"))
        self._details_text.setMinimumHeight(92)
        self._details_text.setMaximumHeight(150)
        self._details_text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._diagnostics_panel.add_widget(self._details_text)

        root.addWidget(self._diagnostics_panel)

    def _apply_style(self) -> None:
        p = get_palette()
        arrow_svg = (
            "data:image/svg+xml;utf8,%3Csvg xmlns='http://www.w3.org/2000/svg' "
            "width='12' height='12' viewBox='0 0 12 12'%3E%3Cpath d='M3 4.5 6 7.5 9 4.5' "
            "fill='none' stroke='%2388888E' stroke-width='1.5' stroke-linecap='round' "
            "stroke-linejoin='round'/%3E%3C/svg%3E"
        )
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
            QWidget#preview_shell {{ background: transparent; border: none; }}
            QFrame#drop_zone {{
                background: {p["surface_elevated"]};
                border: 1px solid {p["border_subtle"]};
                border-radius: 16px;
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
                border: 1px solid {p["accent"]};
                border-radius: 12px;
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
                border-radius: 12px;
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
                border: 1px solid {p["accent"]};
                border-radius: 14px;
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
            QPushButton#mode_btn {{
                background: {p["surface"]};
                color: {p["muted_text"]};
                border: 1px solid {p["border_default"]};
                border-radius: 9px;
                font-size: 12px;
                font-weight: 600;
                padding: 7px 12px;
            }}
            QPushButton#mode_btn:hover {{
                color: {p["text"]};
                border: 1px solid {p["accent"]};
            }}
            QPushButton#mode_btn:checked {{
                background: {p["accent"]};
                color: white;
                border: 1px solid {p["accent"]};
            }}
            QPushButton#preview_tab_btn {{
                background: {p["surface"]};
                color: {p["muted_text"]};
                border: 1px solid {p["border_default"]};
                border-radius: 9px;
                font-size: 12px;
                font-weight: 600;
                padding: 7px 14px;
            }}
            QPushButton#preview_tab_btn:hover {{
                color: {p["text"]};
                border: 1px solid {p["accent"]};
            }}
            QPushButton#preview_tab_btn:checked {{
                background: {p["accent"]};
                color: white;
                border: 1px solid {p["accent"]};
            }}
            QPushButton#preview_tab_btn:disabled {{
                background: {p["surface"]};
                color: {p["muted_text"]};
                border: 1px solid {p["border_subtle"]};
            }}
            QComboBox#lang_combo {{
                background: {p["input_bg"]};
                color: {p["text"]};
                border: 1px solid {p["input_border"]};
                border-radius: 12px;
                padding: 0 8px;
                font-size: 13px;
            }}
            QComboBox#lang_combo:hover {{
                border: 1px solid {p["border_strong"]};
            }}
            QComboBox::drop-down {{
                border: none;
                width: 28px;
            }}
            QComboBox::down-arrow {{
                image: url("{arrow_svg}");
                width: 12px;
                height: 12px;
            }}
            QLabel#status_text {{
                color: {p["text"]};
                font-size: 13px;
            }}
            QLabel#activity_text {{
                color: {p["text"]};
                font-size: 13px;
                font-weight: 600;
            }}
            QLabel#status_indicator_text {{
                color: {p["muted_text"]};
                font-size: 12px;
            }}
            QLabel#diagnostics_text {{
                color: {p["muted_text"]};
                font-size: 11px;
            }}
            QTextEdit#technical_details {{
                background: {p["surface"]};
                color: {p["text"]};
                border: 1px solid {p["border_subtle"]};
                border-radius: 12px;
                padding: 10px;
                font-size: 11px;
            }}
            QTextEdit#reading_preview {{
                background: {p["surface"]};
                color: {p["text"]};
                border: 1px solid {p["border_subtle"]};
                border-radius: 14px;
                padding: 16px 18px;
                font-size: 14px;
                selection-background-color: {p["accent"]};
                selection-color: white;
            }}
            QLabel#arrow_label {{
                color: {p["muted_text"]};
                font-size: 16px;
            }}
            QFrame#collapsible_content {{
                background: {p["surface"]};
                border: 1px solid {p["border_subtle"]};
                border-radius: 12px;
            }}
            QSplitter#preview_splitter::handle {{
                background: transparent;
            }}
            QSplitter#preview_splitter::handle:horizontal {{
                width: 12px;
                margin: 18px 0;
                border-radius: 6px;
                background: {p["surface_alt"]};
                border: 1px solid {p["border_subtle"]};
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

    def _clear_progress_log(self) -> None:
        self._progress_log = []
        self._refresh_progress_log()

    def _append_progress(self, text: str) -> None:
        message = (text or "").strip()
        if not message:
            return
        if self._progress_log and self._progress_log[-1] == message:
            return
        self._progress_log.append(message)
        self._progress_log = self._progress_log[-24:]
        self._refresh_progress_log()

    def _refresh_progress_log(self) -> None:
        if hasattr(self, "_details_text"):
            if self._progress_log:
                self._details_text.setPlainText("\n".join(f"- {line}" for line in self._progress_log))
            else:
                self._details_text.clear()

    def _show_pipeline_info(self) -> None:
        info = (
            f"Pipeline version: {IMAGE_TRANSLATION_PIPELINE_VERSION}\n\n"
            "OCR engines: Windows OCR, Tesseract, EasyOCR, Legacy OCR\n"
            "Translation: Google (free), DeepL, OpenAI (premium)\n"
            "Output: Text overlay on original image"
        )
        QMessageBox.information(self, t("screen.about_pipeline"), info)

    def _set_status(self, text: str) -> None:
        self._activity_widget.set_done(text)

    def _set_busy_status(self) -> None:
        self._activity_widget.set_busy(t("screen.translating"))

    def _set_done_status(self, text: str | None = None) -> None:
        self._activity_widget.set_done(text or t("screen.done"))

    def _set_error_status(self, text: str) -> None:
        self._activity_widget.set_error(text)

    def _get_provider(self):
        provider = getattr(self._translator_window, "_translation_provider", None)
        return provider or DEFAULT_PROVIDER

    def _set_preview_mode(self, mode: str) -> None:
        mode = mode if mode in {"split", "single"} else "split"
        if self._preview_mode == mode:
            self._apply_preview_mode()
            return
        self._preview_mode = mode
        self._settings.setValue("image_translate/preview_mode", mode)
        self._apply_preview_mode()

    def _set_result_preview_mode(self, mode: str) -> None:
        mode = mode if mode in {"overlay", "reading"} else "overlay"
        if mode == "reading" and not self._result_has_reading_text():
            mode = "overlay"
        self._result_preview_mode = mode
        self._settings.setValue("image_translate/result_preview_mode", mode)
        self._apply_result_preview_state()

    def _set_single_preview_content(self, content: str) -> None:
        content = content if content in {"original", "result", "reading"} else "result"
        if content == "result" and self._result is None:
            content = "original"
        if content == "reading" and not self._result_has_reading_text():
            content = "result" if self._result is not None else "original"
        self._single_preview_content = content
        self._settings.setValue("image_translate/single_preview_content", content)
        self._refresh_single_preview()

    def _result_has_reading_text(self) -> bool:
        if self._result is None:
            return False
        return bool((getattr(self._result, "reading_text", "") or "").strip())

    def _result_prefers_reading(self) -> bool:
        return bool(getattr(self._result, "document_preview_available", False) and self._result_has_reading_text())

    def _use_width_fit_for_image(self, image: Image.Image | None) -> bool:
        if image is None:
            return False
        width, height = image.size
        if width <= 0 or height <= 0:
            return False
        return (width / float(height)) <= 1.35

    def _apply_preview_fit_modes(self) -> None:
        original_mode = "width" if self._use_width_fit_for_image(self._input_image) else "contain"
        self._original_preview.set_fit_mode(original_mode)
        if self._result is None:
            self._result_preview.set_fit_mode(original_mode)
            self._single_preview.set_fit_mode(original_mode)
            return
        result_image = getattr(self._result, "output_image", None)
        result_mode = "width" if self._result_prefers_reading() or self._use_width_fit_for_image(result_image) else "contain"
        self._result_preview.set_fit_mode(result_mode)
        self._single_preview.set_fit_mode(original_mode if self._single_preview_content == "original" else result_mode)

    def _apply_result_preview_state(self) -> None:
        has_reading = self._result_has_reading_text()
        if self._result_preview_mode == "reading" and not has_reading:
            self._result_preview_mode = "overlay"
        self._result_overlay_btn.setChecked(self._result_preview_mode == "overlay")
        self._result_reading_btn.setChecked(self._result_preview_mode == "reading")
        self._result_reading_btn.setEnabled(has_reading)
        self._result_stack.setCurrentWidget(
            self._reading_preview if self._result_preview_mode == "reading" and has_reading else self._result_preview
        )
        self._apply_preview_fit_modes()

    def _apply_preview_mode(self) -> None:
        split = self._preview_mode == "split" and self.width() >= 1180
        self._split_mode_btn.setChecked(split)
        self._single_mode_btn.setChecked(not split)
        self._split_preview.setVisible(split)
        self._single_preview_card.setVisible(not split)
        self._apply_result_preview_state()
        self._refresh_single_preview()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_preview_mode()

    def _refresh_single_preview(self) -> None:
        if not hasattr(self, "_single_preview"):
            return
        has_result = self._result is not None
        has_reading = self._result_has_reading_text()
        if self._single_preview_content == "result" and not has_result:
            self._single_preview_content = "original"
        if self._single_preview_content == "reading" and not has_reading:
            self._single_preview_content = "result" if has_result else "original"
        self._single_original_btn.setChecked(self._single_preview_content == "original")
        self._single_result_btn.setChecked(self._single_preview_content == "result")
        self._single_reading_btn.setChecked(self._single_preview_content == "reading")
        self._single_result_btn.setEnabled(has_result)
        self._single_reading_btn.setEnabled(has_reading)

        if self._single_preview_content == "original":
            self._single_stack.setCurrentWidget(self._single_preview)
            self._single_preview.set_image(_pil_to_qpixmap(self._input_image) if self._input_image is not None else None)
        elif self._single_preview_content == "result":
            self._single_stack.setCurrentWidget(self._single_preview)
            pixmap = _pil_to_qpixmap(self._result.output_image) if has_result else None
            self._single_preview.set_image(pixmap)
        else:
            self._single_stack.setCurrentWidget(self._single_reading_preview)
            self._single_reading_preview.setPlainText(getattr(self._result, "reading_text", "") or "")

        if self._single_preview.pixmap() is None and self._input_image is None and not has_result:
            self._single_preview.set_placeholder(t("screen.drop_hint"))

    def _show_pixmap_fullscreen(self, pixmap: QPixmap, title: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(900, 760)
        layout = QVBoxLayout(dialog)
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setPixmap(pixmap)
        scroll.setWidget(label)
        layout.addWidget(scroll)
        dialog.exec()

    def _show_original_fullscreen(self) -> None:
        if self._input_image is None:
            return
        self._show_pixmap_fullscreen(_pil_to_qpixmap(self._input_image), t("screen.original"))

    def _show_active_single_preview(self) -> None:
        if self._single_preview_content == "original":
            self._show_original_fullscreen()
        elif self._single_preview_content == "result":
            self._show_result_fullscreen()

    def _set_input_image(self, image: Image.Image, path: str | None = None) -> None:
        self._input_image = image.convert("RGB")
        if path is None:
            self._temp_input_path = self._save_temp_input(self._input_image)
            self._input_path = self._temp_input_path
        else:
            self._input_path = path
        self._original_preview.set_image(_pil_to_qpixmap(self._input_image))
        if self._result is None:
            self._single_preview_content = "original"
        self._result_preview_mode = "overlay"
        self._reading_preview.clear()
        self._single_reading_preview.clear()
        self._apply_preview_fit_modes()
        self._apply_result_preview_state()
        self._translate_btn.setEnabled(True)
        self._refresh_single_preview()
        self._set_done_status(t("translator.status_ready"))

    def _save_temp_input(self, image: Image.Image) -> str:
        handle = tempfile.NamedTemporaryFile(delete=False, suffix=".png")
        handle.close()
        image.save(handle.name)
        return handle.name

    def _set_result(self, result) -> None:
        self._result = result
        self._result_preview.set_image(_pil_to_qpixmap(result.output_image))
        reading_text = (getattr(result, "reading_text", "") or "").strip()
        self._reading_preview.setPlainText(reading_text)
        self._single_reading_preview.setPlainText(reading_text)
        preferred_single = "reading" if self._result_prefers_reading() else "result"
        if self._result_prefers_reading():
            self._result_preview_mode = "reading"
        elif self._result_preview_mode == "reading" and not reading_text:
            self._result_preview_mode = "overlay"
        self._apply_preview_fit_modes()
        self._apply_result_preview_state()
        if self._preview_mode == "single":
            self._single_preview_content = preferred_single
        self._save_btn.setEnabled(True)
        self._refresh_single_preview()
        engine = getattr(result, "ocr_engine_used", "unknown")
        layout_mode = getattr(result, "layout_mode", "region_overlay")
        warnings = [warning for warning in getattr(result, "warnings", []) if warning]
        self._append_progress(t("screen.engine_used", engine=_ocr_engine_label(engine)))
        self._append_progress(t("screen.layout_mode", mode=layout_mode))
        if warnings:
            self._append_progress(t("screen.fallback_reason", reason=" | ".join(warnings)))
        phase_timings = getattr(result, "phase_timings", {}) or {}
        if phase_timings:
            ordered = [name for name in ("load", "normalize", "ocr", "layout", "translate", "render", "total") if name in phase_timings]
            timing_summary = ", ".join(f"{name}: {phase_timings[name]:.1f}s" for name in ordered)
            if timing_summary:
                self._append_progress(t("screen.timing_summary", details=timing_summary))
        self._append_progress(
            t(
                "screen.done_with_pipeline",
                version=getattr(result, "pipeline_version", IMAGE_TRANSLATION_PIPELINE_VERSION),
            )
        )
        self._set_done_status(
            t(
                "screen.done_with_pipeline",
                version=getattr(result, "pipeline_version", IMAGE_TRANSLATION_PIPELINE_VERSION),
            )
        )
        if result.debug_dir:
            self._append_progress(t("screen.debug_saved", path=result.debug_dir))
        try:
            provider = getattr(self._get_provider(), "name", "")
            add_screen_entry(
                str(self._src_combo.currentData() or "auto"),
                str(self._tgt_combo.currentData() or "ru"),
                input_text=os.path.basename(self._input_path or "") or t("screen.original"),
                output_text=t(
                    "history.screen_overlay_ready",
                    version=getattr(result, "pipeline_version", IMAGE_TRANSLATION_PIPELINE_VERSION),
                ),
                provider=provider,
                file_path=self._input_path or "",
                meta={
                    "image_size": [result.output_image.width, result.output_image.height],
                    "ocr_engine": getattr(result, "ocr_engine_used", ""),
                    "layout_mode": getattr(result, "layout_mode", ""),
                    "debug_dir": getattr(result, "debug_dir", ""),
                },
            )
        except Exception:
            pass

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
        self._reading_preview.clear()
        self._single_reading_preview.clear()
        self._save_btn.setEnabled(False)
        self._apply_result_preview_state()
        self._refresh_single_preview()
        self._clear_progress_log()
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
            self._reading_preview.clear()
            self._single_reading_preview.clear()
            self._save_btn.setEnabled(False)
            self._apply_result_preview_state()
            self._refresh_single_preview()
            self._clear_progress_log()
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
        self.mascot_state_requested.emit("SCANNING")
        self._clear_progress_log()
        self._append_progress(t("screen.translating"))
        self._set_busy_status()
        worker = ImageTranslateWorker(
            self._input_path,
            self._src_combo.currentData(),
            self._tgt_combo.currentData(),
            self._get_provider(),
            debug=self._debug_check.isChecked(),
        )
        worker.signals.progress.connect(self._append_progress)
        worker.signals.finished.connect(self._on_translation_finished)
        worker.signals.failed.connect(self._on_translation_failed)
        self._worker = worker
        self._thread_pool.start(worker)

    def _on_translation_finished(self, result) -> None:
        self._toggle_busy(False)
        self._set_result(result)
        self.mascot_state_requested.emit("SUCCESS")

    def _on_translation_failed(self, message: str) -> None:
        self._toggle_busy(False)
        self.mascot_state_requested.emit("IDLE")
        self._append_progress(message)
        self._set_error_status(message)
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
        self._diagnostics_btn.setEnabled(True)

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
        self._show_pixmap_fullscreen(_pil_to_qpixmap(self._result.output_image), t("screen.result"))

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
