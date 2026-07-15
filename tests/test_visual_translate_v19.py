from __future__ import annotations

from types import SimpleNamespace

import pytest
from PIL import Image

import lingo.core.image_translator as image_translator
import lingo.core.ocr_multilang as ocr_multilang
import lingo.ui.pages.image_translate_page as image_page
from lingo.core.image_translator import (
    ImageTranslationOptions,
    OCRWord,
    TextLine,
    TextRegion,
    TranslationUnavailableError,
    _render_regions_with_diagnostics,
    _structure_regions_for_overlay,
    _translate_regions,
)
from lingo.core.translate_providers import BatchTranslationResult, GoogleProvider


def _line(text: str, y: int, *, x: int = 20, h: int = 18, zone: str = "main") -> TextLine:
    words: list[OCRWord] = []
    cursor = x
    for token in text.split():
        width = max(8, len(token) * 7)
        words.append(OCRWord(token, cursor, y, width, h, 94.0, "fixture"))
        cursor += width + 5
    return TextLine(
        words=words,
        text=text,
        x=x,
        y=y,
        w=max(1, cursor - x),
        h=h,
        baseline_y=y + h * 0.82,
        zone_id=zone,
        render_w=760 if zone == "main" else 180,
    )


def _region(lines: list[TextLine]) -> TextRegion:
    return TextRegion(
        lines=lines,
        source_text="\n".join(line.text for line in lines),
        x=min(line.x for line in lines),
        y=min(line.y for line in lines),
        w=max(line.x + line.w for line in lines) - min(line.x for line in lines),
        h=max(line.y + line.h for line in lines) - min(line.y for line in lines),
        zone_id=lines[0].zone_id,
    )


def test_toc_items_are_independent_and_heading_numbers_are_normalized() -> None:
    image = Image.new("RGB", (240, 520), "white")
    lines = [
        _line("Article. 1.", 20, zone="sidebar_right"),
        _line("Section. 1.", 46, x=42, zone="sidebar_right"),
        _line("Section, 2.", 70, x=42, zone="sidebar_right"),
        _line("Georgia", 118, x=42, zone="sidebar_right"),
    ]

    structured = _structure_regions_for_overlay([_region(lines)], image)

    assert [region.layout_kind for region in structured] == [
        "heading", "heading", "heading", "list_item",
    ]
    assert [region.source_text for region in structured[:3]] == [
        "Article. I.", "Section. 1.", "Section. 2.",
    ]
    assert all(len(region.lines) == 1 for region in structured)


def test_section_two_keeps_six_slots_and_the_paragraph_gap() -> None:
    image = Image.new("RGB", (900, 240), "white")
    lines = [
        _line("Section. 2.", 10),
        _line("The House of Representatives shall be composed of Members", 44),
        _line("chosen every second Year by the People of the several States", 67),
        _line("and the Electors shall have the Qualifications required", 90),
        _line("No Person shall be a Representative under twenty five Years", 132),
        _line("or have been seven Years a Citizen of the United States", 155),
        _line("when elected by that State.", 178),
    ]

    structured = _structure_regions_for_overlay([_region(lines)], image)

    assert [region.layout_kind for region in structured] == ["heading", "prose", "prose"]
    assert [len(region.lines) for region in structured] == [1, 3, 3]


class _StatesProvider:
    name = "states-fixture"

    def translate_many(self, texts, source, target, **_kwargs):
        translations = []
        for text in texts:
            translations.append({
                "Delaware": "Делавэр",
                "Maryland": "Мэриленд",
                "Georgia": "Грузия",
            }.get(text, "Переведено"))
        return BatchTranslationResult(translations, request_count=1)


def test_georgia_is_corrected_only_inside_a_us_state_list() -> None:
    image = Image.new("RGB", (300, 180), "white")
    regions = []
    for index, state in enumerate(("Delaware", "Maryland", "Georgia")):
        line = _line(state, 20 + index * 28, zone="sidebar_right")
        region = _region([line])
        region.layout_kind = "list_item"
        regions.append(region)

    translated = _translate_regions(
        regions, image, "en", "ru", _StatesProvider(), ImageTranslationOptions(),
    )

    assert [region.translated_text for region in translated] == [
        "Делавэр", "Мэриленд", "Джорджия",
    ]


def test_legal_and_compact_ui_glossary_is_stable() -> None:
    apply_glossary = GoogleProvider._apply_ui_document_glossary

    assert apply_glossary("Article", "Раздел", "ru") == "Статья"
    assert apply_glossary("Section", "Статья", "ru") == "Раздел"
    assert apply_glossary("Accessibility", "Специальные возможности", "ru") == "Доступность"


class _MixedScriptProvider:
    name = "mixed-script-fixture"

    def __init__(self) -> None:
        self.texts: list[str] = []

    def translate_many(self, texts, source, target, **_kwargs):
        self.texts.extend(texts)
        return BatchTranslationResult(["Документы" for _ in texts], request_count=1)


def test_auto_ru_translates_only_the_remaining_latin_line() -> None:
    image = Image.new("RGB", (420, 100), "white")
    region = _region([
        _line("Посмотреть другую ветку", 18, zone="sidebar_left"),
        _line("Documents", 44, zone="sidebar_left"),
    ])
    provider = _MixedScriptProvider()

    translated = _translate_regions(
        [region], image, "auto", "ru", provider, ImageTranslationOptions(),
    )

    assert provider.texts == ["Documents"]
    assert len(translated) == 1
    assert translated[0].translated_text == "Документы"


def test_renderer_uses_every_source_slot_without_micro_font() -> None:
    image = Image.new("RGB", (900, 120), "white")
    lines = [
        _line("All legislative Powers shall be vested in a Congress", 22),
        _line("of the United States and a House of Representatives", 52),
    ]
    region = _region(lines)
    region.layout_kind = "prose"
    region.translation_status = "translated"
    region.translated_text = (
        "Все законодательные полномочия принадлежат Конгрессу Соединённых Штатов "
        "и Палате представителей"
    )
    image_translator._assign_translated_lines(region)

    _output, _mode, _warnings, diagnostics = _render_regions_with_diagnostics(
        image, [region], ImageTranslationOptions(),
    )

    block = diagnostics["blocks"][0]
    assert region.render_status == "rendered"
    assert block["source_line_count"] == block["target_line_count"] == 2
    assert block["font_scale"] >= 0.85


def test_native_tesseract_input_is_not_reduced_below_2000_pixels() -> None:
    normal = ocr_multilang._prepare_image(Image.new("RGB", (1328, 934), "white"))
    large = ocr_multilang._prepare_image(Image.new("RGB", (3200, 1600), "white"))

    assert normal.size == (1328, 934)
    assert large.size == (2000, 1000)


@pytest.mark.parametrize("trigger", ["auto", "manual"])
def test_worker_retries_only_transport_and_reuses_analysis(monkeypatch, trigger: str) -> None:
    calls: list[ImageTranslationOptions] = []
    completed: list[tuple[int, object]] = []

    def fake_translate(_image, source_lang, target_lang, provider, options):
        calls.append(options)
        if len(calls) == 1:
            options.analysis_cache = {"layout": "reused"}
            options.translation_requests_used = 1
            raise TranslationUnavailableError(
                "translation_deadline", retryable=True, provider="fixture",
            )
        return SimpleNamespace(diagnostics={})

    monkeypatch.setattr(image_page, "translate_image_buffer", fake_translate)
    monkeypatch.setattr(image_page.time, "sleep", lambda _seconds: None)
    worker = image_page.ImageTranslateWorker(
        Image.new("RGB", (40, 30), "white"), "en", "ru", object(),
        generation=7, trigger=trigger,
    )
    worker.signals.finished.connect(lambda generation, result: completed.append((generation, result)))

    worker.run()

    assert len(calls) == 2
    assert calls[0] is calls[1]
    assert calls[1].analysis_cache == {"layout": "reused"}
    assert completed[0][0] == 7
    assert completed[0][1].diagnostics["automation"]["cold_retry_count"] == 1


@pytest.mark.parametrize("reason", ["provider_rate_limited", "source_text_leak"])
def test_auto_worker_does_not_retry_non_transport_failures(monkeypatch, reason: str) -> None:
    calls = 0
    failures: list[object] = []

    def fake_translate(_image, source_lang, target_lang, provider, options):
        nonlocal calls
        calls += 1
        raise TranslationUnavailableError(reason, retryable=False, provider="fixture")

    monkeypatch.setattr(image_page, "translate_image_buffer", fake_translate)
    worker = image_page.ImageTranslateWorker(
        Image.new("RGB", (40, 30), "white"), "en", "ru", object(),
        generation=8, trigger="auto",
    )
    worker.signals.failed.connect(lambda _generation, error: failures.append(error))

    worker.run()

    assert calls == 1
    assert failures[0].reason == reason
