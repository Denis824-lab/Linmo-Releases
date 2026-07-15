from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QSizePolicy

from lingo.core.image_translator import OCRWord, TextLine, TranslationUnavailableError
from lingo.ui.pages.image_translate_page import (
    ClickablePreviewLabel,
    ComparisonImageView,
    CropSelectionDialog,
    ImageTranslatePage,
    ZoomableImageView,
    _CropCanvas,
)


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_zoomable_view_fits_large_images_without_upscaling_small_images() -> None:
    app = _app()
    view = ZoomableImageView("")
    view.resize(800, 600)
    view.show()
    app.processEvents()

    view.set_image(QPixmap(1920, 1080))
    app.processEvents()
    assert view.zoom_percent() < 100

    view.set_image(QPixmap(500, 500))
    app.processEvents()
    assert view.zoom_percent() == 100
    view.show_actual_size()
    assert view.zoom_percent() == 100
    view.close()


def test_comparison_view_keeps_both_images_in_one_zoomable_canvas() -> None:
    app = _app()
    view = ComparisonImageView("")
    view.resize(800, 600)
    view.show()
    original = QPixmap(1000, 500)
    original.fill(Qt.GlobalColor.black)
    result = QPixmap(1000, 500)
    result.fill(Qt.GlobalColor.white)
    view.set_images(original, result, 0.35)
    app.processEvents()

    assert view.pixmap() is not None
    assert view._label._divider_ratio == 0.35
    view.set_divider_ratio(0.7)
    assert view._label._divider_ratio == 0.7
    view.close()


def test_preview_transform_uses_centered_pixmap_rect_and_word_boxes() -> None:
    app = _app()
    label = ClickablePreviewLabel()
    label.resize(1000, 600)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    pixmap = QPixmap(400, 200)
    pixmap.fill(Qt.GlobalColor.white)
    label.setPixmap(pixmap)
    word = OCRWord("Text", 100, 50, 50, 20, 0.0, "windows_ocr:en", confidence_available=False)
    line = TextLine(words=[word], text="Text", x=100, y=50, w=50, h=20)
    region = SimpleNamespace(x=0, y=0, w=400, h=200, lines=[line], translated_text="Текст")
    label.set_uncertain_regions([region], QSize(400, 200))
    label.show()
    app.processEvents()

    assert label.image_rect() == QRectF(300, 200, 400, 200)
    assert label.source_to_view_rect(QRectF(100, 50, 50, 20)) == QRectF(400, 250, 50, 20)
    assert label.view_to_source_point(QPointF(299, 250)) is None
    assert label.view_to_source_point(QPointF(425, 260)) == QPointF(125, 60)
    assert label._region_source_rects(region) == [QRectF(100, 50, 50, 20)]

    label._hover_uncertain_region = region
    label.update()
    app.processEvents()
    rendered = label.grab().toImage()
    orange_points: list[tuple[int, int]] = []
    for y in range(rendered.height()):
        for x in range(rendered.width()):
            color = rendered.pixelColor(x, y)
            if color.red() > 220 and 110 < color.green() < 220 and color.blue() < 140:
                orange_points.append((x, y))
    assert orange_points
    assert all(label.image_rect().contains(QPointF(x, y)) for x, y in orange_points)
    word_rect = label.source_to_view_rect(QRectF(100, 50, 50, 20)).adjusted(-2, -2, 2, 2)
    assert all(word_rect.contains(QPointF(x, y)) for x, y in orange_points)

    zoomed = QPixmap(800, 400)
    zoomed.fill(Qt.GlobalColor.white)
    label.setPixmap(zoomed)
    assert label.image_rect() == QRectF(100, 100, 800, 400)
    assert label.source_to_view_rect(QRectF(100, 50, 50, 20)) == QRectF(300, 200, 100, 40)
    label.close()


def test_normal_translation_never_opens_crop_dialog(monkeypatch) -> None:
    app = _app()
    page = ImageTranslatePage(SimpleNamespace(_translation_provider=SimpleNamespace(name="probe")))
    page._thread_pool = SimpleNamespace(start=lambda worker: None)
    monkeypatch.setattr(
        CropSelectionDialog,
        "exec",
        lambda *_args: (_ for _ in ()).throw(AssertionError("crop dialog must be explicit")),
    )
    page._set_input_image(Image.new("RGB", (320, 180), "white"))

    page._translate_current()

    assert page._worker is not None
    assert page._worker.input_image.size == (320, 180)
    page._toggle_busy(False)
    page.close()
    app.processEvents()


def test_explicit_crop_geometry_is_clamped_to_the_pixmap() -> None:
    app = _app()
    canvas = _CropCanvas(Image.new("RGB", (400, 200), "white"))
    canvas.resize(1000, 600)
    canvas.show()
    app.processEvents()

    rect = canvas._pixmap_rect()
    assert rect == canvas.contentsRect().adjusted(0, 50, 0, -50)
    assert canvas._clamp_to_pixmap(rect.topLeft() - QPoint(100, 100)) == rect.topLeft()
    assert canvas._clamp_to_pixmap(rect.bottomRight() + QPoint(100, 100)) == rect.bottomRight()
    canvas.close()


def test_image_page_never_overflows_real_scroll_viewport() -> None:
    app = _app()
    page = ImageTranslatePage(SimpleNamespace(_translation_provider=SimpleNamespace(name="probe")))
    page._warmup_worker = object()
    interactive = [
        page._select_btn, page._paste_btn, page._save_btn, page._crop_btn,
        page._src_combo, page._tgt_combo, page._translate_btn,
        page._debug_check, page._ocr_langs_btn, page._diagnostics_btn, page._enhance_btn,
    ]
    page._enhance_btn.show()
    page._activity_widget.set_error("A very long transport status " * 30)

    for width in (540, 1086, 1640):
        page.resize(width, 900)
        page.show()
        app.processEvents()
        page._apply_responsive_layout()
        app.processEvents()
        viewport = page._page_scroll.viewport()
        assert page._page_scroll.horizontalScrollBar().maximum() == 0
        assert page._page_widget.width() <= viewport.width()
        for widget in interactive:
            top_left = widget.mapTo(viewport, QPoint(0, 0))
            assert top_left.x() >= 0
            assert top_left.x() + widget.width() <= viewport.width()
    page.close()


def test_crop_button_uses_the_same_control_baseline_as_file_actions() -> None:
    app = _app()
    page = ImageTranslatePage(SimpleNamespace(_translation_provider=SimpleNamespace(name="probe")))
    assert page._crop_btn.objectName() == "secondary_btn"
    assert page._crop_btn.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.MinimumExpanding
    assert page._crop_btn.height() == page._save_btn.height()
    page.close()
    app.processEvents()


def test_crop_reuses_the_initial_image_and_starts_translation(monkeypatch) -> None:
    app = _app()
    page = ImageTranslatePage(SimpleNamespace(_translation_provider=SimpleNamespace(name="probe")))
    page._thread_pool = SimpleNamespace(start=lambda worker: None)
    original = Image.new("RGB", (400, 200), "white")
    page._set_input_image(original, auto_translate=False)
    page._set_input_image(original.crop((0, 0, 100, 100)), auto_translate=False, crop_source_image=original)

    class AcceptedCrop:
        def __init__(self, image, _parent) -> None:
            assert image.size == original.size
        def exec(self): return QDialog.DialogCode.Accepted
        def selected_box(self): return (200, 20, 120, 80)

    monkeypatch.setattr("lingo.ui.pages.image_translate_page.CropSelectionDialog", AcceptedCrop)
    page._crop_input_image()
    app.processEvents()

    assert page._input_image.size == (120, 80)
    assert page._crop_source_image.size == original.size
    assert page._worker is not None
    page.close()
    app.processEvents()


def test_manual_retry_reuses_preserved_image_analysis() -> None:
    app = _app()
    page = ImageTranslatePage(SimpleNamespace(_translation_provider=SimpleNamespace(name="probe")))
    page._thread_pool = SimpleNamespace(start=lambda worker: None)
    page._set_input_image(Image.new("RGB", (320, 180), "white"), auto_translate=False)
    analysis = object()
    error = TranslationUnavailableError("direct_timeout")
    error.analysis = analysis
    error.performance_diagnostics = {}

    page._on_translation_failed(page._input_generation, error)
    page._translate_current(trigger="manual")

    assert page._worker.analysis is analysis
    page._toggle_busy(False)
    page.close()
    app.processEvents()
