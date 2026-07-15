"""Image translation page with redesigned Fluent/Material UI."""

from __future__ import annotations

import os
import time
from collections import Counter
from math import sin, tau

from PIL import Image
from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QPropertyAnimation, QRunnable, QThreadPool, Qt, Signal, QSize, QEasingCurve, QTimer, QSettings, QEvent
from PySide6.QtGui import QColor, QDragEnterEvent, QDragLeaveEvent, QDropEvent, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QSizePolicy,
    QTextEdit,
    QToolTip,
    QVBoxLayout,
    QWidget,
    QRubberBand,
)

import translator_core as core
from lingo.core.image_translator import (
    IMAGE_TRANSLATION_PIPELINE_VERSION,
    ImageTranslationOptions,
    TranslationUnavailableError,
    translate_image_buffer,
)
from lingo.core.easyocr_manager import EASYOCR_MANAGER
from lingo.core.history import add_screen_entry
from lingo.core.translate_providers import DEFAULT_PROVIDER, build_visual_translation_provider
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


class _CropCanvas(QLabel):
    selection_completed = Signal()
    """Scaled image preview with a pixel-accurate rubber-band selection."""

    def __init__(self, image: Image.Image, parent=None) -> None:
        super().__init__(parent)
        self._image = image
        self._start = QPoint()
        self._dragging = False
        self._selection = QRect()
        self._rubber_band = QRubberBand(QRubberBand.Shape.Rectangle, self)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(480, 280)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_pixmap()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_pixmap()

    def _update_pixmap(self) -> None:
        if self.width() < 2 or self.height() < 2:
            return
        pixmap = _pil_to_qpixmap(self._image).scaled(
            self.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        self.setPixmap(pixmap)

    def _pixmap_rect(self) -> QRect:
        pixmap = self.pixmap()
        if pixmap is None or pixmap.isNull():
            return QRect()
        draw_w, draw_h = min(self.width(), pixmap.width()), min(self.height(), pixmap.height())
        return QRect((self.width() - draw_w) // 2, (self.height() - draw_h) // 2, draw_w, draw_h)

    def _clamp_to_pixmap(self, point: QPoint) -> QPoint:
        rect = self._pixmap_rect()
        return QPoint(
            max(rect.left(), min(rect.right(), point.x())),
            max(rect.top(), min(rect.bottom(), point.y())),
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            if not self._pixmap_rect().contains(point):
                return
            self._start = self._clamp_to_pixmap(point)
            self._dragging = True
            self._selection = QRect(self._start, self._start)
            self._rubber_band.setGeometry(self._selection)
            self._rubber_band.show()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self._selection = QRect(self._start, self._clamp_to_pixmap(event.position().toPoint())).normalized()
            self._rubber_band.setGeometry(self._selection)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._dragging:
                return
            self._selection = QRect(self._start, self._clamp_to_pixmap(event.position().toPoint())).normalized()
            self._rubber_band.setGeometry(self._selection)
            self._dragging = False
            self._start = QPoint()
            if self.selected_box() is not None:
                self.selection_completed.emit()

    def selected_box(self) -> tuple[int, int, int, int] | None:
        selection = self._selection.intersected(self.contentsRect())
        pixmap = self.pixmap()
        if selection.width() < 12 or selection.height() < 12 or pixmap is None or pixmap.isNull():
            return None
        pixmap_rect = self._pixmap_rect()
        draw_w, draw_h = pixmap_rect.width(), pixmap_rect.height()
        offset_x, offset_y = pixmap_rect.x(), pixmap_rect.y()
        selection = selection.intersected(pixmap_rect)
        if selection.width() < 12 or selection.height() < 12:
            return None
        scale_x, scale_y = self._image.width / draw_w, self._image.height / draw_h
        return (int((selection.x() - offset_x) * scale_x), int((selection.y() - offset_y) * scale_y), max(1, int(selection.width() * scale_x)), max(1, int(selection.height() * scale_y)))


class CropSelectionDialog(QDialog):
    def __init__(self, image: Image.Image, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("screen.capture_scope_area"))
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(t("screen.crop_hint")))
        self._canvas = _CropCanvas(image, self)
        self._canvas.selection_completed.connect(self.accept)
        layout.addWidget(self._canvas, 1)
        # Mouse release is the confirmation, just like the Alt+Z capture
        # workflow.  Escape/Cancel remain available for a deliberate abort.
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(860, 620)

    def selected_box(self) -> tuple[int, int, int, int] | None:
        return self._canvas.selected_box()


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
        "windows_ocr+tesseract": "Windows OCR + Tesseract",
        "tesseract": "Tesseract",
        "easyocr": "EasyOCR",
        "none": "N/A",
    }.get(engine or "none", engine)


class _WorkerSignals(QObject):
    progress = Signal(int, str)
    finished = Signal(int, object)
    failed = Signal(int, object)


class _WarmupSignals(QObject):
    finished = Signal(bool, float, str)


class ProviderWarmupWorker(QRunnable):
    def __init__(self, provider) -> None:
        super().__init__()
        self.provider = provider
        self.signals = _WarmupSignals()

    def run(self) -> None:
        started = time.perf_counter()
        ok = True
        detail = ""
        try:
            warm_up = getattr(self.provider, "warm_up", None)
            if callable(warm_up):
                ok = bool(warm_up(timeout_seconds=1.5))
        except Exception as exc:
            ok = False
            detail = str(exc)
        self.signals.finished.emit(ok, time.perf_counter() - started, detail)


class ImageTranslateWorker(QRunnable):
    def __init__(
        self,
        input_image: Image.Image,
        source_lang: str,
        target_lang: str,
        provider,
        easyocr_reader: object | None = None,
        enhanced_ocr: bool = False,
        baseline_result=None,
        debug: bool = False,
        generation: int = 0,
        trigger: str = "manual",
        analysis=None,
    ) -> None:
        super().__init__()
        self.input_image = input_image.copy()
        self.source_lang = source_lang
        self.target_lang = target_lang
        self.provider = provider
        self.easyocr_reader = easyocr_reader
        self.enhanced_ocr = enhanced_ocr
        self.baseline_result = baseline_result
        self.debug = debug
        self.generation = int(generation)
        self.trigger = trigger if trigger in {"auto", "manual", "enhanced"} else "manual"
        self.analysis = analysis
        self.signals = _WorkerSignals()

    def run(self) -> None:
        options = ImageTranslationOptions(
            debug=self.debug,
            status_callback=lambda message: self.signals.progress.emit(self.generation, message),
            easyocr_reader=self.easyocr_reader,
            enhanced_ocr=self.enhanced_ocr,
            allow_easyocr_fallback=self.enhanced_ocr,
            prefer_windows_ocr=not self.enhanced_ocr,
            prefer_tesseract_fallback=not self.enhanced_ocr,
            baseline_regions=(
                list(getattr(self.baseline_result, "regions", []) or [])
                if self.enhanced_ocr
                else None
            ),
            analysis=self.analysis,
        )
        retry_count = 0
        started = time.perf_counter()
        while True:
            try:
                result = translate_image_buffer(
                    self.input_image,
                    source_lang=self.source_lang,
                    target_lang=self.target_lang,
                    provider=self.provider,
                    options=options,
                )
                result.diagnostics.setdefault("automation", {}).update({
                    "trigger": self.trigger,
                    "generation": self.generation,
                    "cold_retry_count": retry_count,
                    "cold_elapsed_seconds": round(time.perf_counter() - started, 4),
                })
                self.signals.finished.emit(self.generation, result)
                return
            except TranslationUnavailableError as exc:
                can_retry = (
                    self.trigger in {"auto", "manual"}
                    and retry_count == 0
                    and exc.retryable
                    and options.translation_requests_used < options.max_translation_requests
                )
                if can_retry:
                    retry_count = 1
                    self.signals.progress.emit(self.generation, t("screen.progress_cold_retry"))
                    time.sleep(0.1)
                    continue
                if not exc.provider:
                    exc.provider = str(getattr(self.provider, "name", "") or "")
                exc.analysis = options.analysis
                exc.performance_diagnostics = dict(options.performance_diagnostics)
                self.signals.failed.emit(self.generation, exc)
                return
            except Exception as exc:
                self.signals.failed.emit(self.generation, {"error": exc, "analysis": options.analysis})
                return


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
        self._text.setMinimumWidth(0)
        self._text.setWordWrap(True)
        self._text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self._text, 1)

        self._loader = InfinityLoader(self)
        layout.addWidget(self._loader)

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

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._uncertain_regions: list[object] = []
        self._source_size = QSize()
        self._hover_uncertain_region: object | None = None

    def set_uncertain_regions(self, regions: list[object], source_size: QSize) -> None:
        self._uncertain_regions = list(regions)
        self._source_size = source_size
        self._hover_uncertain_region = None
        self.setMouseTracking(bool(regions))

    def image_rect(self) -> QRectF:
        pixmap = self.pixmap()
        if pixmap is None or pixmap.isNull():
            return QRectF()
        contents = self.contentsRect()
        ratio = max(1.0, float(pixmap.devicePixelRatio()))
        width = float(pixmap.width()) / ratio
        height = float(pixmap.height()) / ratio
        alignment = self.alignment()
        if alignment & Qt.AlignmentFlag.AlignHCenter:
            x = contents.x() + (contents.width() - width) / 2.0
        elif alignment & Qt.AlignmentFlag.AlignRight:
            x = contents.right() - width + 1.0
        else:
            x = float(contents.x())
        if alignment & Qt.AlignmentFlag.AlignVCenter:
            y = contents.y() + (contents.height() - height) / 2.0
        elif alignment & Qt.AlignmentFlag.AlignBottom:
            y = contents.bottom() - height + 1.0
        else:
            y = float(contents.y())
        return QRectF(x, y, width, height)

    def source_to_view_rect(self, source_rect: QRectF) -> QRectF:
        image_rect = self.image_rect()
        if image_rect.isEmpty() or self._source_size.width() <= 0 or self._source_size.height() <= 0:
            return QRectF()
        mapped = QRectF(
            image_rect.left() + source_rect.left() * image_rect.width() / self._source_size.width(),
            image_rect.top() + source_rect.top() * image_rect.height() / self._source_size.height(),
            source_rect.width() * image_rect.width() / self._source_size.width(),
            source_rect.height() * image_rect.height() / self._source_size.height(),
        )
        return mapped.intersected(image_rect)

    def view_to_source_point(self, point: QPointF) -> QPointF | None:
        image_rect = self.image_rect()
        if image_rect.isEmpty() or not image_rect.contains(point):
            return None
        return QPointF(
            (point.x() - image_rect.left()) * self._source_size.width() / max(1.0, image_rect.width()),
            (point.y() - image_rect.top()) * self._source_size.height() / max(1.0, image_rect.height()),
        )

    def _region_source_rects(self, region: object) -> list[QRectF]:
        width = max(1, self._source_size.width())
        height = max(1, self._source_size.height())
        rects: list[QRectF] = []
        for line in list(getattr(region, "lines", []) or []):
            for word in list(getattr(line, "words", []) or []):
                left = max(0.0, min(float(width - 1), float(getattr(word, "x", 0))))
                top = max(0.0, min(float(height - 1), float(getattr(word, "y", 0))))
                right = max(left + 1.0, min(float(width), float(getattr(word, "x", 0) + max(1, getattr(word, "w", 1)))))
                bottom = max(top + 1.0, min(float(height), float(getattr(word, "y", 0) + max(1, getattr(word, "h", 1)))))
                rects.append(QRectF(left, top, right - left, bottom - top))
        if rects:
            return rects
        left = max(0.0, min(float(width - 1), float(getattr(region, "x", 0))))
        top = max(0.0, min(float(height - 1), float(getattr(region, "y", 0))))
        right = max(left + 1.0, min(float(width), float(getattr(region, "x", 0) + max(1, getattr(region, "w", 1)))))
        bottom = max(top + 1.0, min(float(height), float(getattr(region, "y", 0) + max(1, getattr(region, "h", 1)))))
        return [QRectF(left, top, right - left, bottom - top)]

    def _paint_region_overlay(self) -> None:
        region = self._hover_uncertain_region
        image_rect = self.image_rect()
        if region is None or image_rect.isEmpty():
            return
        path = QPainterPath()
        for source_rect in self._region_source_rects(region):
            view_rect = self.source_to_view_rect(source_rect)
            if not view_rect.isEmpty():
                highlighted = view_rect.adjusted(-1.0, -1.0, 1.0, 1.0).intersected(image_rect)
                path.addRoundedRect(highlighted, 2.0, 2.0)
        if path.isEmpty():
            return
        painter = QPainter(self)
        painter.setClipRect(image_rect)
        painter.setBrush(QColor(255, 184, 77, 38))
        painter.setPen(QPen(QColor("#ffb84d"), 1.5))
        painter.drawPath(path)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        self._paint_region_overlay()

    def mouseMoveEvent(self, event) -> None:
        if self._uncertain_regions and self._source_size.width() > 0 and self._source_size.height() > 0:
            source_point = self.view_to_source_point(event.position())
            for region in self._uncertain_regions if source_point is not None else []:
                if any(rect.contains(source_point) for rect in self._region_source_rects(region)):
                    if self._hover_uncertain_region is not region:
                        self._hover_uncertain_region = region
                        self.update()
                    text = (getattr(region, "translated_text", "") or "").strip()
                    QToolTip.showText(event.globalPosition().toPoint(), text or t("screen.unrecognized_fragment"), self)
                    return
        if self._hover_uncertain_region is not None:
            self._hover_uncertain_region = None
            self.update()
        QToolTip.hideText()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class ComparisonPreviewLabel(ClickablePreviewLabel):
    """One canvas that reveals original on the left and translated output on the right."""

    divider_changed = Signal(float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._original_pixmap = QPixmap()
        self._divider_ratio = 0.5
        self._dragging_divider = False

    def set_comparison(self, original: QPixmap, result: QPixmap, ratio: float) -> None:
        self._original_pixmap = original
        self._divider_ratio = max(0.0, min(1.0, float(ratio)))
        self.setPixmap(result)
        self.update()

    def _divider_x(self) -> float:
        rect = self.image_rect()
        return rect.left() + rect.width() * self._divider_ratio

    def paintEvent(self, event) -> None:
        QLabel.paintEvent(self, event)
        image_rect = self.image_rect()
        if image_rect.isEmpty() or self._original_pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        split_x = self._divider_x()
        painter.save()
        painter.setClipRect(QRectF(image_rect.left(), image_rect.top(), split_x - image_rect.left(), image_rect.height()))
        painter.drawPixmap(image_rect.toRect(), self._original_pixmap)
        painter.restore()
        painter.setPen(QPen(QColor("#64ffda"), 2))
        painter.drawLine(int(split_x), int(image_rect.top()), int(split_x), int(image_rect.bottom()))
        painter.setBrush(QColor("#64ffda"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(split_x - 9, image_rect.center().y() - 9, 18, 18))
        painter.setPen(QColor("#101216"))
        painter.drawText(QRectF(split_x - 9, image_rect.center().y() - 9, 18, 18), Qt.AlignmentFlag.AlignCenter, "↔")
        painter.end()
        self._paint_region_overlay()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and abs(event.position().x() - self._divider_x()) <= 18:
            self._dragging_divider = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging_divider:
            rect = self.image_rect()
            if not rect.isEmpty():
                self._divider_ratio = max(0.0, min(1.0, (event.position().x() - rect.left()) / rect.width()))
                self.divider_changed.emit(self._divider_ratio)
                self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging_divider:
            self._dragging_divider = False
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ZoomableImageView(QScrollArea):
    clicked = Signal()
    zoom_changed = Signal(int)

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
        self._panning = False
        self._pan_origin = QPoint()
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

    def set_uncertain_regions(self, regions: list[object], source_size: QSize) -> None:
        self._label.set_uncertain_regions(regions, source_size)

    def reset_zoom(self) -> None:
        self._zoom_multiplier = 1.0
        self._refresh()

    def show_actual_size(self) -> None:
        fit_scale = self._fit_scale()
        self._zoom_multiplier = 1.0 / max(0.0001, fit_scale)
        self._refresh()

    def zoom_percent(self) -> int:
        return int(round(self._fit_scale() * self._zoom_multiplier * 100))

    def _fit_scale(self) -> float:
        if self._base_pixmap is None or self._base_pixmap.isNull():
            return 1.0
        view_w = max(1, self.viewport().width() - 24)
        view_h = max(1, self.viewport().height() - 24)
        base_w = max(1, self._base_pixmap.width())
        base_h = max(1, self._base_pixmap.height())
        if self._fit_mode == "width":
            return min(1.0, view_w / base_w)
        return min(1.0, view_w / base_w, view_h / base_h)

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
        self.zoom_changed.emit(self.zoom_percent())

    def wheelEvent(self, event) -> None:
        if self._base_pixmap is None or self._base_pixmap.isNull():
            super().wheelEvent(event)
            return
        angle = event.angleDelta().y()
        if angle == 0:
            super().wheelEvent(event)
            return
        old_w = max(1, self._label.width())
        cursor = event.position().toPoint()
        old_h_value = self.horizontalScrollBar().value()
        old_v_value = self.verticalScrollBar().value()
        self._zoom_multiplier *= 1.12 if angle > 0 else 1 / 1.12
        self._zoom_multiplier = max(0.5, min(4.5, self._zoom_multiplier))
        self._refresh()
        ratio = self._label.width() / old_w
        self.horizontalScrollBar().setValue(int((old_h_value + cursor.x()) * ratio - cursor.x()))
        self.verticalScrollBar().setValue(int((old_v_value + cursor.y()) * ratio - cursor.y()))
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._base_pixmap is not None:
            self._panning = True
            self._pan_origin = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._panning:
            point = event.position().toPoint()
            delta = point - self._pan_origin
            self._pan_origin = point
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh()


class ComparisonImageView(ZoomableImageView):
    """Zoomable single viewport for before/after comparison."""

    divider_changed = Signal(float)

    def __init__(self, placeholder: str, parent=None) -> None:
        super().__init__(placeholder, parent)
        self.takeWidget()
        self._label = ComparisonPreviewLabel()
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.divider_changed.connect(self.divider_changed.emit)
        self.setWidget(self._label)
        self._original_pixmap: QPixmap | None = None
        self._divider_ratio = 0.5

    def set_images(self, original: QPixmap | None, result: QPixmap | None, divider_ratio: float) -> None:
        self._original_pixmap = original
        self._base_pixmap = result
        self._divider_ratio = max(0.0, min(1.0, divider_ratio))
        self._zoom_multiplier = 1.0
        self._refresh()

    def set_divider_ratio(self, ratio: float) -> None:
        self._divider_ratio = max(0.0, min(1.0, ratio))
        if isinstance(self._label, ComparisonPreviewLabel):
            self._label._divider_ratio = self._divider_ratio
            self._label.update()

    def _refresh(self) -> None:
        if self._base_pixmap is None or self._base_pixmap.isNull() or self._original_pixmap is None or self._original_pixmap.isNull():
            self._set_placeholder()
            return
        fit_scale = self._fit_scale()
        scale = max(0.15, min(6.0, fit_scale * self._zoom_multiplier))
        size = QSize(max(1, int(self._base_pixmap.width() * scale)), max(1, int(self._base_pixmap.height() * scale)))
        result = self._base_pixmap.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        original = self._original_pixmap.scaled(result.size(), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._label.setText("")
        self._label.set_comparison(original, result, self._divider_ratio)
        self._label.resize(result.size())
        self.zoom_changed.emit(self.zoom_percent())


class ImageTranslatePage(QWidget):
    mascot_state_requested = Signal(str)

    def __init__(self, translator_window, parent=None) -> None:
        super().__init__(parent)
        self._translator_window = translator_window
        self._thread_pool = QThreadPool.globalInstance()
        self._input_image: Image.Image | None = None
        self._crop_source_image: Image.Image | None = None
        self._input_path: str | None = None
        self._result = None
        self._analysis = None
        self._worker = None
        self._easyocr_ready = False
        self._pending_enhance = False
        self._last_translation_image: Image.Image | None = None
        self._pending_auto_translate = False
        self._input_generation = 0
        self._queued_generation = 0
        self._worker_generation = 0
        self._warmup_worker = None
        self._warmup_diagnostics = {"ok": False, "elapsed_seconds": 0.0, "detail": "not_started"}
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
        if self._single_preview_content not in {"original", "result", "compare", "reading"}:
            self._single_preview_content = "result"
        self._compare_divider_ratio = float(self._settings.value("image_translate/compare_divider", 0.5) or 0.5)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self._setup_ui()
        self._auto_translate_timer = QTimer(self)
        self._auto_translate_timer.setSingleShot(True)
        self._auto_translate_timer.timeout.connect(self._request_auto_translate)
        self._src_combo.currentIndexChanged.connect(self._on_ocr_language_changed)
        self._easyocr_timer = QTimer(self)
        self._easyocr_timer.setInterval(150)
        self._easyocr_timer.timeout.connect(self._refresh_easyocr_readiness)
        self._apply_style()
        self._apply_preview_mode()
        self._apply_responsive_layout()
        self._paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        self._paste_shortcut.activated.connect(self._paste_from_clipboard)
        QTimer.singleShot(0, self._start_provider_warmup)

    def _setup_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._page_scroll = QScrollArea(self)
        self._page_scroll.setWidgetResizable(True)
        self._page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._page_scroll.setObjectName("screen_page_scroll")
        self._page_scroll.viewport().installEventFilter(self)
        outer.addWidget(self._page_scroll)

        self._page_widget = QWidget()
        self._page_widget.setMinimumWidth(0)
        self._page_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._page_scroll.setWidget(self._page_widget)

        root = QVBoxLayout(self._page_widget)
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
        self._original_zone.setMinimumSize(240, 260)
        self._original_zone.file_dropped.connect(self._load_image_from_path)
        self._original_zone.image_dropped.connect(self._on_zone_image_dropped)
        self._original_preview = ZoomableImageView(t("screen.drop_hint"), self._original_zone)
        self._original_preview.clicked.connect(self._show_original_fullscreen)
        self._original_zone.layout().addWidget(self._original_preview)
        self._split_preview.addWidget(self._original_zone)

        self._result_card = CardFrame()
        self._result_card.setMinimumSize(240, 260)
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
        self._single_preview_card.setMinimumSize(240, 300)
        single_layout = QVBoxLayout(self._single_preview_card)
        single_layout.setContentsMargins(12, 12, 12, 12)
        single_layout.setSpacing(8)

        self._single_header_layout = QGridLayout()
        single_header = self._single_header_layout
        single_header.setSpacing(8)

        self._single_original_btn = AppButton(t("screen.original"))
        self._single_original_btn.setObjectName("preview_tab_btn")
        self._single_original_btn.setCheckable(True)
        self._single_original_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._single_original_btn.clicked.connect(lambda: self._set_single_preview_content("original"))
        single_header.addWidget(self._single_original_btn, 0, 0)

        self._single_result_btn = AppButton(t("screen.preview_overlay"))
        self._single_result_btn.setObjectName("preview_tab_btn")
        self._single_result_btn.setCheckable(True)
        self._single_result_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._single_result_btn.clicked.connect(lambda: self._set_single_preview_content("result"))
        single_header.addWidget(self._single_result_btn, 0, 1)

        self._single_compare_btn = AppButton(t("screen.preview_compare"))
        self._single_compare_btn.setObjectName("preview_tab_btn")
        self._single_compare_btn.setCheckable(True)
        self._single_compare_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._single_compare_btn.clicked.connect(lambda: self._set_single_preview_content("compare"))
        single_header.addWidget(self._single_compare_btn, 0, 2)

        self._single_reading_btn = AppButton(t("screen.preview_reading"))
        self._single_reading_btn.setObjectName("preview_tab_btn")
        self._single_reading_btn.setCheckable(True)
        self._single_reading_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._single_reading_btn.clicked.connect(lambda: self._set_single_preview_content("reading"))
        single_header.addWidget(self._single_reading_btn, 0, 3)

        single_layout.addLayout(single_header)

        self._single_stack = QStackedWidget(self._single_preview_card)
        self._single_preview = ZoomableImageView(t("screen.drop_hint"), self._single_preview_card)
        self._single_preview.clicked.connect(self._show_active_single_preview)
        self._single_stack.addWidget(self._single_preview)
        self._compare_preview = ComparisonImageView(t("screen.drop_hint"), self._single_preview_card)
        self._compare_preview.divider_changed.connect(self._set_compare_divider_ratio)
        self._single_stack.addWidget(self._compare_preview)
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

        self._controls_card = CardFrame()
        self._controls_layout = QGridLayout(self._controls_card)
        controls_layout = self._controls_layout
        controls_layout.setContentsMargins(16, 12, 16, 12)
        controls_layout.setSpacing(12)

        self._file_group = QWidget(self._controls_card)
        self._file_layout = QGridLayout(self._file_group)
        file_group = self._file_layout
        file_group.setContentsMargins(0, 0, 0, 0)
        file_group.setSpacing(8)

        self._select_btn = AppButton(t("screen.select_screenshot"), "primary")
        self._select_btn.setObjectName("primary_btn")
        self._select_btn.setFixedHeight(36)
        self._select_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._select_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._select_btn.clicked.connect(self._choose_file)
        file_group.addWidget(self._select_btn, 0, 0)

        self._paste_btn = AppButton(t("screen.paste"))
        self._paste_btn.setObjectName("secondary_btn")
        self._paste_btn.setFixedHeight(36)
        self._paste_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._paste_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._paste_btn.clicked.connect(self._paste_from_clipboard)
        file_group.addWidget(self._paste_btn, 0, 1)

        self._save_btn = AppButton(t("screen.save_result"))
        self._save_btn.setObjectName("secondary_btn")
        self._save_btn.setFixedHeight(36)
        self._save_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._save_btn.setEnabled(False)
        self._save_btn.clicked.connect(self._save_result)
        file_group.addWidget(self._save_btn, 0, 2)

        # Cropping is an explicit image-editing action, not a tertiary link.
        # Give it the same hit target and visual baseline as Open/Paste/Save.
        self._crop_btn = AppButton(t("screen.crop_action"))
        self._crop_btn.setObjectName("secondary_btn")
        self._crop_btn.setFixedHeight(36)
        self._crop_btn.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self._crop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._crop_btn.setEnabled(False)
        self._crop_btn.clicked.connect(self._crop_input_image)
        file_group.addWidget(self._crop_btn, 0, 3)

        self._language_group = QWidget(self._controls_card)
        lang_group = QHBoxLayout(self._language_group)
        lang_group.setContentsMargins(0, 0, 0, 0)
        lang_group.setSpacing(8)

        self._src_combo = AppComboBox()
        self._src_combo.setObjectName("lang_combo")
        self._src_combo.setMinimumWidth(150)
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
        self._tgt_combo.setMinimumWidth(120)
        self._tgt_combo.setFixedHeight(36)
        self._tgt_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for code, name in _language_items(include_auto=False):
            self._tgt_combo.addItem(name, code)
        target_index = self._tgt_combo.findData("ru")
        if target_index >= 0:
            self._tgt_combo.setCurrentIndex(target_index)
        lang_group.addWidget(self._tgt_combo)

        self._translate_btn = PulseButton(t("screen.translate_btn"))
        self._translate_btn.setObjectName("accent_btn")
        self._translate_btn.setFixedHeight(42)
        self._translate_btn.setMinimumWidth(180)
        self._translate_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._translate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._translate_btn.setEnabled(False)
        self._translate_btn.clicked.connect(lambda: self._translate_current(trigger="manual"))
        controls_layout.addWidget(self._file_group, 0, 0)
        controls_layout.addWidget(self._language_group, 0, 1)
        controls_layout.addWidget(self._translate_btn, 0, 2)
        controls_layout.setColumnStretch(0, 3)
        controls_layout.setColumnStretch(1, 3)
        controls_layout.setColumnStretch(2, 3)

        root.addWidget(self._controls_card)

        self._status_card = CardFrame()
        self._status_layout = QGridLayout(self._status_card)
        status_layout = self._status_layout
        status_layout.setContentsMargins(16, 10, 16, 10)
        status_layout.setSpacing(12)

        self._activity_widget = TranslationStatusWidget()
        status_layout.addWidget(self._activity_widget, 0, 0)

        self._debug_check = ToggleSwitch(t("screen.save_diagnostics"))
        self._debug_check.setObjectName("debug_check")
        self._debug_check.setChecked(False)
        self._debug_check.setToolTip(t("screen.save_diagnostics_hint"))
        status_layout.addWidget(self._debug_check, 0, 1)

        self._ocr_langs_btn = AppButton(t("screen.install_ocr_languages"), "ghost")
        self._ocr_langs_btn.setObjectName("ghost_btn")
        self._ocr_langs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ocr_langs_btn.clicked.connect(self._open_ocr_languages)
        status_layout.addWidget(self._ocr_langs_btn, 0, 2)

        self._diagnostics_btn = AppButton(t("screen.show_details"), "ghost")
        self._diagnostics_btn.setObjectName("ghost_btn")
        self._diagnostics_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._diagnostics_btn.clicked.connect(self._toggle_diagnostics)
        status_layout.addWidget(self._diagnostics_btn, 0, 3)

        self._enhance_btn = AppButton(t("screen.enhance_ocr"), "ghost")
        self._enhance_btn.setObjectName("ghost_btn")
        self._enhance_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._enhance_btn.setToolTip(t("screen.enhance_ocr_hint"))
        self._enhance_btn.clicked.connect(self._enhance_translation)
        self._enhance_btn.hide()
        status_layout.addWidget(self._enhance_btn, 0, 4)
        status_layout.setColumnStretch(0, 1)

        root.addWidget(self._status_card)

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
            "OCR engines: Windows OCR + Tesseract; EasyOCR on demand\n"
            "Translation: Google (free), DeepL, OpenAI (premium)\n"
            "Output: line_mirror overlay with safe overflow preservation"
        )
        QMessageBox.information(self, t("screen.about_pipeline"), info)

    def _set_status(self, text: str) -> None:
        self._activity_widget.set_done(text)

    def _selected_ocr_language(self) -> str:
        return str(self._src_combo.currentData() or "auto")

    def _on_ocr_language_changed(self) -> None:
        self._easyocr_ready = EASYOCR_MANAGER.state(self._selected_ocr_language()).status == "ready"

    def _refresh_easyocr_readiness(self) -> None:
        """Track optional EasyOCR preparation without blocking the fast path."""
        source_lang = self._selected_ocr_language()
        state = EASYOCR_MANAGER.state(source_lang)
        if state.status == "idle" and self._pending_enhance:
            EASYOCR_MANAGER.warm_up_async(source_lang)
            state = EASYOCR_MANAGER.state(source_lang)

        self._easyocr_ready = state.status == "ready"
        busy = self._worker is not None
        if self._easyocr_ready:
            self._easyocr_timer.stop()
            self._enhance_btn.setEnabled(not busy and self._input_image is not None)
            if self._pending_enhance and self._input_image is not None and not busy:
                self._pending_enhance = False
                self._append_progress(t("screen.easyocr_ready"))
                QTimer.singleShot(0, self._start_enhanced_translation)
            return

        if state.status == "failed":
            self._easyocr_timer.stop()
            self._pending_enhance = False
            self._enhance_btn.setEnabled(True)
            self._set_error_status(t("screen.easyocr_failed", error=state.detail))
        elif self._pending_enhance:
            if not self._easyocr_timer.isActive():
                self._easyocr_timer.start()
            self._enhance_btn.setEnabled(False)
            self._activity_widget.set_busy(t("screen.easyocr_preparing"))

    def _start_provider_warmup(self) -> None:
        if self._warmup_worker is not None:
            return
        worker = ProviderWarmupWorker(self._get_provider())
        worker.signals.finished.connect(self._on_provider_warmup_finished)
        self._warmup_worker = worker
        self._thread_pool.start(worker)

    def _on_provider_warmup_finished(self, ok: bool, elapsed_seconds: float, detail: str) -> None:
        self._warmup_worker = None
        self._warmup_diagnostics = {
            "ok": bool(ok),
            "elapsed_seconds": round(float(elapsed_seconds), 4),
            "detail": detail or ("ready" if ok else "unavailable"),
        }

    def _queue_auto_translate(self) -> None:
        if self._input_image is None:
            return
        self._pending_auto_translate = True
        self._queued_generation = self._input_generation
        self._auto_translate_timer.start(0)

    def _request_auto_translate(self) -> None:
        if not self._pending_auto_translate or self._input_image is None:
            return
        if self._worker is not None:
            return
        generation = self._queued_generation
        if generation != self._input_generation:
            return
        self._pending_auto_translate = False
        self._translate_current(trigger="auto", generation=generation)

    def _append_worker_progress(self, generation: int, message: str) -> None:
        if generation == self._input_generation:
            self._append_progress(message)

    def _set_busy_status(self) -> None:
        self._activity_widget.set_busy(t("screen.translating"))

    def _set_done_status(self, text: str | None = None) -> None:
        self._activity_widget.set_done(text or t("screen.done"))

    def _set_error_status(self, text: str) -> None:
        self._activity_widget.set_error(text)

    def _get_provider(self):
        provider = getattr(self._translator_window, "_translation_provider", None)
        return build_visual_translation_provider(provider or DEFAULT_PROVIDER)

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
        content = content if content in {"original", "result", "compare", "reading"} else "result"
        if content == "result" and self._result is None:
            content = "original"
        if content == "compare" and (self._result is None or self._input_image is None):
            content = "result" if self._result is not None else "original"
        if content == "reading" and not self._result_has_reading_text():
            content = "result" if self._result is not None else "original"
        self._single_preview_content = content
        self._settings.setValue("image_translate/single_preview_content", content)
        self._refresh_single_preview()

    def _set_compare_divider_ratio(self, ratio: float) -> None:
        self._compare_divider_ratio = max(0.0, min(1.0, float(ratio)))
        self._settings.setValue("image_translate/compare_divider", self._compare_divider_ratio)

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
        self._compare_preview.set_fit_mode(result_mode)

    def _apply_result_preview_state(self) -> None:
        has_reading = self._result_has_reading_text()
        if self._result_preview_mode == "reading" and not has_reading:
            self._result_preview_mode = "overlay"
        self._result_overlay_btn.setChecked(self._result_preview_mode == "overlay")
        self._result_reading_btn.setChecked(self._result_preview_mode == "reading")
        self._result_reading_btn.setEnabled(has_reading)
        if self._result_preview_mode == "reading" and has_reading:
            self._result_stack.setCurrentWidget(self._reading_preview)
        else:
            self._result_stack.setCurrentWidget(self._result_preview)
        self._apply_preview_fit_modes()

    def _apply_preview_mode(self) -> None:
        split = self._preview_mode == "split" and self._available_viewport_width() >= 1180
        self._split_mode_btn.setChecked(split)
        self._single_mode_btn.setChecked(not split)
        self._split_preview.setVisible(split)
        self._single_preview_card.setVisible(not split)
        self._apply_result_preview_state()
        self._refresh_single_preview()

    def _available_viewport_width(self) -> int:
        if hasattr(self, "_page_scroll"):
            width = self._page_scroll.viewport().width()
            if width > 0:
                return width
        return max(0, self.width())

    @staticmethod
    def _layout_width_hint(widgets: list[QWidget], spacing: int = 12) -> int:
        visible = [widget for widget in widgets if widget.isVisible()]
        return sum(max(0, widget.sizeHint().width()) for widget in visible) + spacing * max(0, len(visible) - 1)

    def _layout_file_buttons(self, narrow: bool) -> None:
        buttons = [self._select_btn, self._paste_btn, self._save_btn, self._crop_btn]
        for index, button in enumerate(buttons):
            row, column = divmod(index, 2) if narrow else (0, index)
            self._file_layout.addWidget(button, row, column)
        for column in range(4):
            self._file_layout.setColumnStretch(column, 1 if (narrow and column < 2) or not narrow else 0)

    def _layout_preview_tabs(self, narrow: bool) -> None:
        buttons = [
            self._single_original_btn,
            self._single_result_btn,
            self._single_compare_btn,
            self._single_reading_btn,
        ]
        for index, button in enumerate(buttons):
            row, column = divmod(index, 2) if narrow else (0, index)
            self._single_header_layout.addWidget(button, row, column)
        for column in range(4):
            self._single_header_layout.setColumnStretch(column, 1 if (narrow and column < 2) or not narrow else 0)

    def _apply_responsive_layout(self) -> None:
        """Reflow against the real scroll viewport, never the inflated page width."""
        available = max(320, self._available_viewport_width() - 48)
        controls_wide_hint = self._layout_width_hint(
            [self._file_group, self._language_group, self._translate_btn]
        )
        actions_hint = self._layout_width_hint(
            [self._debug_check, self._ocr_langs_btn, self._diagnostics_btn, self._enhance_btn]
        )
        narrow = available < 700
        wide_controls = available >= max(1080, controls_wide_hint)
        wide_status = available >= max(1160, actions_hint + 360)

        self._layout_file_buttons(narrow)
        self._layout_preview_tabs(narrow)
        self._src_combo.setMinimumWidth(0 if narrow else 150)
        self._tgt_combo.setMinimumWidth(0 if narrow else 120)
        self._translate_btn.setMinimumWidth(0 if narrow else 180)

        if wide_controls:
            self._controls_layout.addWidget(self._file_group, 0, 0)
            self._controls_layout.addWidget(self._language_group, 0, 1)
            self._controls_layout.addWidget(self._translate_btn, 0, 2)
        elif narrow:
            self._controls_layout.addWidget(self._file_group, 0, 0, 1, 3)
            self._controls_layout.addWidget(self._language_group, 1, 0, 1, 3)
            self._controls_layout.addWidget(self._translate_btn, 2, 0, 1, 3)
        else:
            self._controls_layout.addWidget(self._file_group, 0, 0, 1, 3)
            self._controls_layout.addWidget(self._language_group, 1, 0, 1, 2)
            self._controls_layout.addWidget(self._translate_btn, 1, 2)

        if wide_status:
            self._status_layout.addWidget(self._activity_widget, 0, 0)
            self._status_layout.addWidget(self._debug_check, 0, 1)
            self._status_layout.addWidget(self._ocr_langs_btn, 0, 2)
            self._status_layout.addWidget(self._diagnostics_btn, 0, 3)
            self._status_layout.addWidget(self._enhance_btn, 0, 4)
        elif narrow:
            self._status_layout.addWidget(self._activity_widget, 0, 0, 1, 2)
            self._status_layout.addWidget(self._debug_check, 1, 0, 1, 2)
            self._status_layout.addWidget(self._ocr_langs_btn, 2, 0)
            self._status_layout.addWidget(self._diagnostics_btn, 2, 1)
            self._status_layout.addWidget(self._enhance_btn, 3, 0, 1, 2)
        else:
            self._status_layout.addWidget(self._activity_widget, 0, 0, 1, 4)
            self._status_layout.addWidget(self._debug_check, 1, 0)
            self._status_layout.addWidget(self._ocr_langs_btn, 1, 1)
            self._status_layout.addWidget(self._diagnostics_btn, 1, 2)
            self._status_layout.addWidget(self._enhance_btn, 1, 3)

        self._page_widget.setMaximumWidth(max(320, self._page_scroll.viewport().width()))
        self._page_widget.updateGeometry()

    def eventFilter(self, watched, event) -> bool:
        if hasattr(self, "_page_scroll") and watched is self._page_scroll.viewport() and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self._apply_preview_mode)
            QTimer.singleShot(0, self._apply_responsive_layout)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_preview_mode()
        if hasattr(self, "_controls_layout"):
            self._apply_responsive_layout()

    def _refresh_single_preview(self) -> None:
        if not hasattr(self, "_single_preview"):
            return
        has_result = self._result is not None
        has_reading = self._result_has_reading_text()
        if self._single_preview_content == "result" and not has_result:
            self._single_preview_content = "original"
        if self._single_preview_content == "compare" and (not has_result or self._input_image is None):
            self._single_preview_content = "result" if has_result else "original"
        if self._single_preview_content == "reading" and not has_reading:
            self._single_preview_content = "result" if has_result else "original"
        self._single_original_btn.setChecked(self._single_preview_content == "original")
        self._single_result_btn.setChecked(self._single_preview_content == "result")
        self._single_compare_btn.setChecked(self._single_preview_content == "compare")
        self._single_reading_btn.setChecked(self._single_preview_content == "reading")
        self._single_result_btn.setEnabled(has_result)
        self._single_compare_btn.setEnabled(has_result and self._input_image is not None)
        self._single_reading_btn.setEnabled(has_reading)

        if self._single_preview_content == "original":
            self._single_stack.setCurrentWidget(self._single_preview)
            self._single_preview.set_image(_pil_to_qpixmap(self._input_image) if self._input_image is not None else None)
        elif self._single_preview_content == "result":
            self._single_stack.setCurrentWidget(self._single_preview)
            pixmap = _pil_to_qpixmap(self._result.output_image) if has_result else None
            self._single_preview.set_image(pixmap)
        elif self._single_preview_content == "compare":
            self._single_stack.setCurrentWidget(self._compare_preview)
            original = _pil_to_qpixmap(self._input_image) if self._input_image is not None else None
            result = _pil_to_qpixmap(self._result.output_image) if has_result else None
            self._compare_preview.set_images(original, result, self._compare_divider_ratio)
        elif self._single_preview_content == "reading":
            self._single_stack.setCurrentWidget(self._single_reading_preview)
            self._single_reading_preview.setPlainText(getattr(self._result, "reading_text", "") or "")

        if self._single_preview.pixmap() is None and self._input_image is None and not has_result:
            self._single_preview.set_placeholder(t("screen.drop_hint"))

    def _show_pixmap_fullscreen(
        self,
        pixmap: QPixmap,
        title: str,
    ) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setObjectName("image_canvas_dialog")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(10, 10, 10, 10)
        toolbar = QHBoxLayout()
        fit_btn = AppButton(t("screen.fit_image"))
        actual_btn = AppButton(t("screen.actual_size"))
        compare_available = self._input_image is not None and self._result is not None
        compare_btn = AppButton(t("screen.preview_compare"))
        compare_btn.setObjectName("preview_tab_btn")
        compare_btn.setCheckable(True)
        compare_btn.setVisible(compare_available)
        zoom_label = QLabel("100%")
        toolbar.addWidget(fit_btn)
        toolbar.addWidget(actual_btn)
        toolbar.addWidget(compare_btn)
        toolbar.addStretch(1)
        toolbar.addWidget(zoom_label)
        layout.addLayout(toolbar)
        canvas = ZoomableImageView("", dialog)
        canvas.set_image(pixmap)
        canvas.zoom_changed.connect(lambda value: zoom_label.setText(f"{value}%"))
        compare_canvas = ComparisonImageView("", dialog)
        if compare_available:
            compare_canvas.set_images(
                _pil_to_qpixmap(self._input_image),
                _pil_to_qpixmap(self._result.output_image),
                self._compare_divider_ratio,
            )
            compare_canvas.divider_changed.connect(self._set_compare_divider_ratio)
            compare_canvas.zoom_changed.connect(lambda value: zoom_label.setText(f"{value}%"))
        canvas_stack = QStackedWidget(dialog)
        canvas_stack.addWidget(canvas)
        canvas_stack.addWidget(compare_canvas)
        layout.addWidget(canvas_stack, 1)

        def update_zoom() -> None:
            active = compare_canvas if compare_btn.isChecked() else canvas
            zoom_label.setText(f"{active.zoom_percent()}%")

        def fit_image() -> None:
            active = compare_canvas if compare_btn.isChecked() else canvas
            active.reset_zoom()
            update_zoom()

        def actual_size() -> None:
            active = compare_canvas if compare_btn.isChecked() else canvas
            active.show_actual_size()
            update_zoom()

        def toggle_compare(enabled: bool) -> None:
            canvas_stack.setCurrentWidget(compare_canvas if enabled else canvas)
            update_zoom()

        fit_btn.clicked.connect(fit_image)
        actual_btn.clicked.connect(actual_size)
        compare_btn.toggled.connect(toggle_compare)
        fit_shortcut = QShortcut(QKeySequence("Ctrl+0"), dialog)
        fit_shortcut.activated.connect(fit_image)
        actual_shortcut = QShortcut(QKeySequence("Ctrl+1"), dialog)
        actual_shortcut.activated.connect(actual_size)
        close_shortcut = QShortcut(QKeySequence("Esc"), dialog)
        close_shortcut.activated.connect(dialog.reject)
        screen = dialog.screen() or QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else self.geometry()
        desired_w = pixmap.width() + 40
        desired_h = pixmap.height() + 100
        if desired_w >= available.width() * 0.85 or desired_h >= available.height() * 0.85:
            dialog.showMaximized()
        else:
            dialog.resize(max(420, desired_w), max(320, desired_h))
        QTimer.singleShot(0, fit_image)
        dialog.exec()

    def _show_original_fullscreen(self) -> None:
        if self._input_image is None:
            return
        self._show_pixmap_fullscreen(
            _pil_to_qpixmap(self._input_image),
            t("screen.original"),
        )

    def _show_active_single_preview(self) -> None:
        if self._single_preview_content == "original":
            self._show_original_fullscreen()
        elif self._single_preview_content == "result":
            self._show_result_fullscreen()
        elif self._single_preview_content == "compare" and self._result is not None:
            self._show_result_fullscreen()

    def _set_input_image(
        self,
        image: Image.Image,
        path: str | None = None,
        *,
        auto_translate: bool = True,
        crop_source_image: Image.Image | None = None,
    ) -> None:
        self._input_generation += 1
        self._result = None
        self._analysis = None
        self._input_image = image.convert("RGB")
        # Crops are independent translation jobs, but always originate from
        # the initially supplied screenshot. This lets a user retry several
        # different weak regions without re-opening the file.
        self._crop_source_image = (
            crop_source_image.copy().convert("RGB")
            if crop_source_image is not None
            else self._input_image.copy()
        )
        self._last_translation_image = None
        self._input_path = path
        self._original_preview.set_image(_pil_to_qpixmap(self._input_image))
        if self._result is None:
            self._single_preview_content = "original"
        self._result_preview_mode = "overlay"
        self._reading_preview.clear()
        self._single_reading_preview.clear()
        self._apply_preview_fit_modes()
        self._apply_result_preview_state()
        self._translate_btn.setEnabled(self._worker is None)
        self._translate_btn.setText(t("screen.translate_btn"))
        self._crop_btn.setEnabled(True)
        self._enhance_btn.hide()
        self._refresh_single_preview()
        self._set_done_status(t("translator.status_ready"))
        if auto_translate:
            self._queue_auto_translate()

    def translate_captured_image(
        self, image: Image.Image, source_lang: str = "auto", target_lang: str = "ru"
    ) -> None:
        """Accept an Alt+Z selection and start visual translation immediately."""
        if image is None:
            return

        source_index = self._src_combo.findData(source_lang)
        if source_index >= 0:
            self._src_combo.setCurrentIndex(source_index)
        target_index = self._tgt_combo.findData(target_lang)
        if target_index >= 0:
            self._tgt_combo.setCurrentIndex(target_index)
        self._set_input_image(image)
        self._result_preview.set_image(None)
        self._reading_preview.clear()
        self._single_reading_preview.clear()
        self._save_btn.setEnabled(False)
        self._apply_result_preview_state()
        self._refresh_single_preview()
        self._clear_progress_log()

    def _set_result(self, result) -> None:
        self._result = result
        self._result_preview.set_image(_pil_to_qpixmap(result.output_image))
        uncertain_regions = [
            region
            for region in getattr(result, "regions", [])
            if getattr(region, "translation_status", "") in {"uncertain", "failed"}
            or getattr(region, "render_status", "") in {"readable_only", "layout_overflow"}
        ]
        result_size = QSize(result.output_image.width, result.output_image.height)
        self._result_preview.set_uncertain_regions(uncertain_regions, result_size)
        self._single_preview.set_uncertain_regions(uncertain_regions, result_size)
        reading_text = (getattr(result, "reading_text", "") or "").strip()
        self._reading_preview.setPlainText(reading_text)
        self._single_reading_preview.setPlainText(reading_text)
        self._result_preview_mode = "overlay"
        self._settings.setValue("image_translate/result_preview_mode", "overlay")
        self._apply_preview_fit_modes()
        self._apply_result_preview_state()
        if self._preview_mode == "single":
            self._single_preview_content = "result"
        self._save_btn.setEnabled(True)
        self._refresh_single_preview()
        engine = getattr(result, "ocr_engine_used", "unknown")
        layout_mode = getattr(result, "layout_mode", "line_mirror")
        warnings = [warning for warning in getattr(result, "warnings", []) if warning]
        translation_info = (getattr(result, "diagnostics", {}) or {}).get("translation", {})
        recognized_count = int(translation_info.get("recognized_region_count", 0))
        translated_count = int(translation_info.get("translated_region_count", 0))
        rendered_count = int(translation_info.get("rendered_region_count", 0))
        readable_only_count = int(translation_info.get("readable_only_region_count", 0))
        failed_regions = list(translation_info.get("failed_regions", []))
        backend = str(translation_info.get("backend", "") or "")
        attempts = list(translation_info.get("attempts", []) or [])
        if backend:
            attempt_summary = ", ".join(
                f"{item.get('endpoint') or item.get('backend')}: {float(item.get('elapsed_seconds', 0.0)):.2f}s ({item.get('reason', '')})"
                for item in attempts
            )
            self._append_progress(
                t(
                    "screen.translation_backend_details",
                    backend=backend,
                    requests=int(translation_info.get("request_count", 0)),
                    details=attempt_summary or "—",
                )
            )
        enhanced_mode = (getattr(result, "diagnostics", {}) or {}).get("ocr", {}).get("mode") == "enhanced"
        enhance_reasons = {
            "ocr_fragment_preserved",
            "ocr_pseudo_language",
            "ocr_case_artifacts",
            "layout_overflow",
        }
        offer_enhancement = (
            any(getattr(region, "status_reason", "") in enhance_reasons for region in uncertain_regions)
            and not enhanced_mode
        )
        self._enhance_btn.setVisible(offer_enhancement)
        self._enhance_btn.setEnabled(offer_enhancement)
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
        self._append_progress(
            t(
                "screen.result_counts",
                recognized=recognized_count,
                translated=translated_count,
                rendered=rendered_count,
                readable=readable_only_count,
                failed=len(failed_regions),
            )
        )
        if failed_regions:
            self._append_progress(
                t("screen.partial_result", translated=translated_count, failed=len(failed_regions))
            )
            reason_counts = Counter(str(item.get("reason") or "unknown") for item in failed_regions)
            compact_reasons = "; ".join(f"{reason} × {count}" for reason, count in reason_counts.most_common(6))
            self._append_progress(t("screen.failure_summary", details=compact_reasons))
            self._set_error_status(t("screen.partial_result", translated=translated_count, failed=len(failed_regions)))
        elif readable_only_count:
            self._set_done_status(
                t(
                    "screen.overlay_partial_result",
                    translated=translated_count,
                    rendered=rendered_count,
                    readable=readable_only_count,
                )
            )
        else:
            self._set_done_status(t("screen.translation_complete", translated=translated_count))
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

    def _crop_input_image(self) -> None:
        """Crop only after an explicit user action; normal translation is full-image."""
        if self._input_image is None or self._worker is not None:
            return
        crop_source = self._crop_source_image or self._input_image
        dialog = CropSelectionDialog(crop_source, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        crop_box = dialog.selected_box()
        if crop_box is None:
            QMessageBox.information(self, t("screen.title"), t("screen.crop_required"))
            return
        x, y, width, height = crop_box
        cropped = crop_source.crop((x, y, x + width, y + height)).convert("RGB")
        self._set_input_image(cropped, auto_translate=True, crop_source_image=crop_source)
        self._result_preview.set_image(None)
        self._reading_preview.clear()
        self._single_reading_preview.clear()
        self._save_btn.setEnabled(False)
        self._clear_progress_log()

    def _load_image_from_path(self, path: str, auto_translate: bool = True) -> None:
        try:
            with Image.open(path) as opened:
                image = opened.convert("RGB")
        except Exception as exc:
            QMessageBox.warning(self, t("screen.title"), t("screen.open_error", error=exc))
            return
        self._set_input_image(image, path, auto_translate=auto_translate)
        self._result = None
        self._result_preview.set_image(None)
        self._reading_preview.clear()
        self._single_reading_preview.clear()
        self._save_btn.setEnabled(False)
        self._apply_result_preview_state()
        self._refresh_single_preview()
        self._clear_progress_log()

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
            return
        if clipboard.mimeData().hasUrls():
            urls = clipboard.mimeData().urls()
            if urls:
                local = urls[0].toLocalFile()
                if local:
                    self._load_image_from_path(local, auto_translate=True)
                    return
        QMessageBox.information(self, t("screen.title"), t("screen.clipboard_empty"))

    def _enhance_translation(self) -> None:
        if self._input_image is None or self._worker is not None:
            return
        self._pending_enhance = True
        state = EASYOCR_MANAGER.state(self._selected_ocr_language())
        if state.status == "ready":
            self._pending_enhance = False
            self._start_enhanced_translation()
            return
        EASYOCR_MANAGER.warm_up_async(self._selected_ocr_language())
        if not self._easyocr_timer.isActive():
            self._easyocr_timer.start()
        self._enhance_btn.setEnabled(False)
        self._activity_widget.set_busy(t("screen.easyocr_preparing"))

    def _start_enhanced_translation(self) -> None:
        self._translate_current(enhanced=True, trigger="enhanced")

    def _translate_current(
        self,
        enhanced: bool = False,
        *,
        trigger: str = "manual",
        generation: int | None = None,
    ) -> None:
        if self._input_image is None:
            QMessageBox.information(self, t("screen.title"), t("screen.clipboard_empty"))
            return
        generation = self._input_generation if generation is None else int(generation)
        if generation != self._input_generation:
            return
        if self._worker is not None:
            if trigger == "auto":
                self._pending_auto_translate = True
                self._queued_generation = generation
            return
        if trigger == "manual":
            self._auto_translate_timer.stop()
            self._pending_auto_translate = False
        easyocr_reader = None
        if enhanced:
            easyocr_reader = EASYOCR_MANAGER.ready_reader(self._selected_ocr_language())
            if easyocr_reader is None:
                self._pending_enhance = True
                self._refresh_easyocr_readiness()
                return

        input_image = (self._last_translation_image or self._input_image) if enhanced else self._input_image
        if not enhanced:
            self._last_translation_image = input_image.copy()

        self._toggle_busy(True)
        self._translate_btn.setText(t("screen.translate_btn"))
        self.mascot_state_requested.emit("SCANNING")
        self._clear_progress_log()
        self._append_progress(t("screen.translating"))
        self._set_busy_status()
        worker = ImageTranslateWorker(
            input_image,
            self._src_combo.currentData(),
            self._tgt_combo.currentData(),
            self._get_provider(),
            easyocr_reader,
            enhanced_ocr=enhanced,
            baseline_result=self._result if enhanced else None,
            debug=self._debug_check.isChecked(),
            generation=generation,
            trigger=trigger,
            analysis=None if enhanced else self._analysis,
        )
        worker.signals.progress.connect(self._append_worker_progress)
        worker.signals.finished.connect(self._on_translation_finished)
        worker.signals.failed.connect(self._on_translation_failed)
        self._worker = worker
        self._worker_generation = generation
        self._thread_pool.start(worker)

    def _release_worker(self) -> None:
        self._worker = None
        self._worker_generation = 0
        self._toggle_busy(False)

    def _run_queued_translation(self) -> None:
        if (
            self._pending_auto_translate
            and self._input_image is not None
            and self._queued_generation == self._input_generation
        ):
            QTimer.singleShot(0, self._request_auto_translate)

    def _on_translation_finished(self, generation: int, result) -> None:
        self._release_worker()
        if generation != self._input_generation:
            self._run_queued_translation()
            return
        automation = result.diagnostics.setdefault("automation", {})
        automation.setdefault("trigger", "manual")
        automation.setdefault("generation", generation)
        automation["warmup"] = dict(self._warmup_diagnostics)
        self._analysis = getattr(result, "analysis", None)
        self._translate_btn.setText(t("screen.translate_btn"))
        self._set_result(result)
        self.mascot_state_requested.emit("SUCCESS")
        self._run_queued_translation()

    def _on_translation_failed(self, generation: int, error: object) -> None:
        self._release_worker()
        if generation != self._input_generation:
            self._run_queued_translation()
            return
        self.mascot_state_requested.emit("IDLE")
        payload = error if isinstance(error, dict) else {
            "error": error,
            "analysis": getattr(error, "analysis", None),
        }
        actual_error = payload.get("error")
        if payload.get("analysis") is not None:
            self._analysis = payload["analysis"]
        if isinstance(actual_error, TranslationUnavailableError):
            reason = actual_error.reason
        else:
            reason = str(actual_error)
        if reason in {"provider_rate_limited", "rate_limited"}:
            message = t("screen.translation_rate_limited")
        elif reason in {"direct_timeout", "translation_deadline"}:
            message = t("screen.translation_direct_timeout")
        elif reason == "invalid_response":
            message = t("screen.translation_invalid_response")
        elif reason in {"provider_unavailable", "provider_error", "empty_translation", "uncertain_translation"} or reason.startswith("all_regions_failed:"):
            message = t("screen.translation_service_unavailable")
        else:
            message = reason
        self._append_progress(message)
        performance = getattr(actual_error, "performance_diagnostics", {}) or {}
        translation_diagnostics = performance.get("translation", {}) if isinstance(performance, dict) else {}
        if translation_diagnostics:
            self._append_progress(
                t(
                    "screen.translation_backend_details",
                    backend=translation_diagnostics.get("backend", "—"),
                    requests=translation_diagnostics.get("request_count", 0),
                    details=str(translation_diagnostics.get("attempts", []) or "—"),
                )
            )
        self._set_error_status(message)
        self._enhance_btn.setVisible(self._input_image is not None)
        self._enhance_btn.setEnabled(self._input_image is not None)
        self._translate_btn.setText(t("screen.retry_translation"))
        self._append_progress(t("screen.analysis_preserved") if self._analysis is not None else message)
        self._run_queued_translation()

    def _toggle_busy(self, busy: bool) -> None:
        self._select_btn.setEnabled(not busy)
        self._paste_btn.setEnabled(not busy)
        self._translate_btn.setEnabled(not busy and self._input_image is not None)
        self._enhance_btn.setEnabled(not busy and self._input_image is not None and self._enhance_btn.isVisible())
        self._save_btn.setEnabled(not busy and self._result is not None)
        self._ocr_langs_btn.setEnabled(not busy)
        self._debug_check.setEnabled(not busy)
        self._src_combo.setEnabled(not busy)
        self._tgt_combo.setEnabled(not busy)
        self._crop_btn.setEnabled(not busy and self._input_image is not None)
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
        self._show_pixmap_fullscreen(
            _pil_to_qpixmap(self._result.output_image),
            t("screen.result"),
        )

    def _on_zone_image_dropped(self, qimage: QImage) -> None:
        self._set_input_image(_qimage_to_pil(qimage))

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
                return
        event.ignore()
