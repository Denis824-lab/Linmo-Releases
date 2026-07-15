from __future__ import annotations

from PIL import Image

from lingo.core.image_translator import (
    ImageTranslationOptions,
    OCRWord,
    TextLine,
    TextRegion,
    TranslationUnavailableError,
    _postcorrect_ocr_text,
    _protect_brand_terms,
    _render_regions_with_diagnostics,
    _clamp_regions_to_page_zones,
    _split_lines_by_page_zones,
    _split_roman_heading,
    _translate_regions,
)
from lingo.core.translate_providers import BatchTranslationResult
from lingo.core.translation_blocks import DOMTranslationAdapter, OcrTranslationBlockAdapter, TranslationBlockSource


class Provider:
    name = "test"

    def translate(self, text: str, source: str, target: str) -> str:
        return "Переведённый текст для безопасного отображения"


class LineBatchProvider:
    name = "line-batch"

    def __init__(self) -> None:
        self.calls = 0

    def translate(self, text: str, source: str, target: str) -> str:
        self.calls += 1
        return text.replace("First source", "Первый перевод").replace("Second source", "Второй перевод")


class CacheOnlyRateLimitedProvider:
    name = "rate-limited"

    @staticmethod
    def translate_many(texts, *_args, **_kwargs):
        return BatchTranslationResult(
            translations=["Переведено из кэша", *([""] * (len(texts) - 1))],
            request_count=1,
            cache_hits=1,
            errors={index: "provider_rate_limited" for index in range(1, len(texts))},
        )


def _line(text: str, x: int, y: int) -> TextLine:
    words = [OCRWord(token, x + index * 42, y, 36, 16, 92.0, "test") for index, token in enumerate(text.split())]
    return TextLine(words=words, text=text, x=x, y=y, w=max(36, len(words) * 42), h=16, baseline_y=y + 13)


def test_page_zone_split_keeps_sidebar_main_and_toc_independent() -> None:
    image = Image.new("RGB", (1800, 900), "white")
    lines = [_line("Left navigation", 180, 40), _line("Main heading", 620, 40), _line("On this page", 1330, 40)]

    split, zones = _split_lines_by_page_zones(lines, image)

    assert len(zones) == 3
    assert [line.zone_id for line in split] == ["sidebar_left", "main", "sidebar_right"]


def test_page_zone_split_never_keeps_sidebar_words_in_a_main_line() -> None:
    image = Image.new("RGB", (1800, 900), "white")
    mixed = TextLine(
        words=[
            OCRWord("Downloads", 180, 120, 90, 16, 95.0, "test"),
            OCRWord("Preamble", 620, 120, 90, 16, 95.0, "test"),
        ],
        text="Downloads Preamble", x=180, y=120, w=530, h=16, baseline_y=133,
    )
    anchors = [_line("Left navigation", 180, 40), _line("Main heading", 620, 40), _line("On this page", 1330, 40)]

    split, zones = _split_lines_by_page_zones([*anchors, mixed], image)
    main_left = next(left for zone_id, left, _right in zones if zone_id == "main")
    main_parts = [line for line in split if line.y == 120 and line.zone_id == "main"]

    assert len(main_parts) == 1
    assert main_parts[0].text == "Preamble"
    assert main_parts[0].x >= main_left


def test_sidebar_translation_uses_column_whitespace_without_crossing_zone() -> None:
    image = Image.new("RGB", (600, 100), "white")
    line = TextLine(
        words=[OCRWord("Accessibility", 20, 24, 92, 18, 95.0, "test")],
        text="Accessibility",
        x=20,
        y=24,
        w=92,
        h=18,
        baseline_y=39,
        zone_id="sidebar_left",
    )
    region = TextRegion(
        lines=[line], source_text=line.text, translated_text="Доступность",
        x=20, y=24, w=92, h=18, zone_id="sidebar_left", translation_status="translated",
    )
    zones = [("sidebar_left", 0, 240), ("main", 240, 600)]

    _clamp_regions_to_page_zones([region], zones, image)
    _output, _mode, _warnings, diagnostics = _render_regions_with_diagnostics(
        image, [region], ImageTranslationOptions(),
    )

    assert line.render_w > line.w
    assert line.x + line.render_w <= 240
    assert region.render_status == "rendered"
    assert diagnostics["blocks"][0]["font_size"] > 7


def test_low_confidence_region_is_translated_when_text_is_structurally_valid() -> None:
    image = Image.new("RGB", (800, 120), "white")
    line = _line("A foreign sentence for translation", 20, 20)
    region = TextRegion(lines=[line], source_text=line.text, x=20, y=20, w=500, h=16, confidence=38.0, quality_score=0.38)

    translated = _translate_regions(
        [region], image, "auto", "ru", Provider(), ImageTranslationOptions(min_overlay_confidence=0.40)
    )

    assert translated[0].translation_status == "translated"
    assert translated[0].preserve_original is False
    assert translated[0].translated_text


def test_cache_only_partial_result_is_not_presented_as_live_translation() -> None:
    image = Image.new("RGB", (800, 180), "white")
    first = _line("First foreign navigation label", 20, 20)
    second = _line("Second foreign navigation label", 20, 80)
    regions = [
        TextRegion(lines=[first], source_text=first.text, x=20, y=20, w=400, h=16),
        TextRegion(lines=[second], source_text=second.text, x=20, y=80, w=400, h=16),
    ]

    try:
        _translate_regions(
            regions, image, "en", "ru", CacheOnlyRateLimitedProvider(), ImageTranslationOptions(),
        )
    except TranslationUnavailableError as exc:
        assert str(exc) == "provider_rate_limited"
    else:
        raise AssertionError("cache-only partial translation must be rejected")


def test_roman_numeral_is_corrected_only_in_article_and_section_heading_context() -> None:
    assert _postcorrect_ocr_text("Article. l.", "en") == "Article. I."
    assert _postcorrect_ocr_text("Section. 1.", "en") == "Section. 1."
    assert _postcorrect_ocr_text("small l value", "en") == "small l value"


def test_roman_numeral_is_protected_before_heading_translation() -> None:
    protected, replacements = _protect_brand_terms("Article. I.")

    assert "I" in replacements.values()
    assert "I" not in protected


def test_invalid_roman_heading_suffix_is_not_rewritten_or_protected() -> None:
    assert _split_roman_heading("Article. ILL.") is None
    protected, replacements = _protect_brand_terms("Article. ILL.")
    assert protected == "Article. ILL."
    assert replacements == {}


def test_renderer_does_not_erase_region_when_translation_needs_more_rows() -> None:
    image = Image.new("RGB", (260, 90), "white")
    line = _line("Original text", 20, 24)
    region = TextRegion(lines=[line], source_text=line.text, translated_text="Очень длинный русский перевод, который не может поместиться в одну исходную строку", x=20, y=24, w=130, h=16, confidence=95.0)

    _output, _mode, _warnings, _diagnostics = _render_regions_with_diagnostics(image, [region], ImageTranslationOptions())

    assert region.render_status == "readable_only"


def test_common_block_contract_supports_ocr_and_dom_sources() -> None:
    region = TextRegion(source_text="Visual text", translated_text="Визуальный текст", x=10, y=20, w=30, h=12, quality_score=0.91, zone_id="main")
    ocr_block = OcrTranslationBlockAdapter.from_region(region, 4)
    dom_blocks = DOMTranslationAdapter.from_nodes([{"id": "node-7", "text": "DOM text", "css_path": "main > p:nth-child(2)"}])

    assert ocr_block.id == "ocr:4"
    assert ocr_block.source is TranslationBlockSource.OCR
    assert ocr_block.context["zone"] == "main"
    assert dom_blocks[0].source is TranslationBlockSource.DOM
    assert dom_blocks[0].context["css_path"] == "main > p:nth-child(2)"


def test_line_mapping_translates_a_paragraph_once_and_keeps_line_boxes() -> None:
    image = Image.new("RGB", (600, 120), "white")
    first, second = _line("First source", 20, 20), _line("Second source", 20, 50)
    region = TextRegion(lines=[first, second], source_text="First source\nSecond source", x=20, y=20, w=180, h=46, confidence=95.0, quality_score=0.95)
    provider = LineBatchProvider()

    translated = _translate_regions([region], image, "en", "ru", provider, ImageTranslationOptions(render_mode="line_mapping"))

    assert provider.calls == 1
    assert [line.translated_text for line in translated[0].lines] == ["Первый перевод", "Второй перевод"]
    assert [(line.x, line.y, line.w, line.h) for line in translated[0].lines] == [(20, 20, first.w, first.h), (20, 50, second.w, second.h)]


def test_line_mapping_keeps_whole_paragraph_original_when_one_line_overflows() -> None:
    image = Image.new("RGB", (320, 100), "white")
    first, second = _line("First source", 20, 20), _line("Second source", 20, 50)
    first.w = second.w = 40
    region = TextRegion(lines=[first, second], source_text="First source\nSecond source", x=20, y=20, w=40, h=46, confidence=95.0, quality_score=0.95)
    provider = LineBatchProvider()
    translated = _translate_regions([region], image, "en", "ru", provider, ImageTranslationOptions(render_mode="line_mapping", ui_min_font_size=8))

    output, mode, _warnings, _diagnostics = _render_regions_with_diagnostics(image, translated, ImageTranslationOptions(render_mode="line_mapping", ui_min_font_size=8))

    assert mode == "line_mapping"
    assert translated[0].translation_status == "translated"
    assert translated[0].render_status == "layout_overflow"
    assert translated[0].status_reason == ""
    assert output.tobytes() == image.tobytes()
