from __future__ import annotations

from PIL import Image, ImageChops, ImageDraw
import pytest

from lingo.core.image_translator import (
    ImageTranslationOptions,
    OCRWord,
    TextLine,
    TextRegion,
    TranslationUnavailableError,
    _apply_visual_region_confidence,
    _build_reading_preview_text,
    _language_decision,
    _known_test_fallback,
    _ocr_language_wave,
    _merge_word_sets,
    _ocr_words_score_for_lang,
    _render_regions,
    _render_regions_with_diagnostics,
    _source_language_leak_warnings,
    _split_ui_line_columns,
    _translation_safety_issue,
    _translate_regions,
    _ui_render_is_safe,
)


class SpyProvider:
    name = "spy"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def translate(self, text: str, source: str, target: str) -> str:
        self.calls.append((text, source, target))
        return "Переведённая английская инструкция"


def _line(text: str, y: int = 20) -> TextLine:
    words: list[OCRWord] = []
    x = 20
    for token in text.split():
        width = max(16, len(token) * 8)
        words.append(OCRWord(token, x, y, width, 18, 92.0, "test"))
        x += width + 8
    return TextLine(words=words, text=text, x=20, y=y, w=max(1, x - 20), h=18, baseline_y=y + 15)


def _region(*lines: TextLine) -> TextRegion:
    return TextRegion(
        lines=list(lines),
        source_text="\n".join(line.text for line in lines),
        x=20,
        y=min(line.y for line in lines),
        w=max(line.w for line in lines),
        h=max(line.y + line.h for line in lines) - min(line.y for line in lines),
        confidence=92.0,
    )


def test_windows_ocr_without_numeric_confidence_is_still_translated() -> None:
    image = Image.new("RGB", (800, 120), "white")
    line = _line("A valid foreign sentence for translation")
    for word in line.words:
        word.source = "windows_ocr:en"
        word.conf = 0.0
        word.confidence_available = False
    region = _region(line)
    region.confidence = 0.0
    region.confidence_available = False
    provider = SpyProvider()

    _apply_visual_region_confidence([region], image)
    translated = _translate_regions([region], image, "en", "ru", provider, ImageTranslationOptions())

    assert region.geometry_safe is True
    assert region.quality_score == region.geometry_score
    assert translated[0].translation_status == "translated"
    assert provider.calls


def test_unsafe_geometry_keeps_pixels_but_not_the_translation() -> None:
    image = Image.new("RGB", (320, 100), "white")
    line = _line("Translate this valid sentence")
    line.words[0].x = -200
    region = _region(line)
    provider = SpyProvider()

    _apply_visual_region_confidence([region], image)
    translated = _translate_regions([region], image, "en", "ru", provider, ImageTranslationOptions())
    output, _mode, _warnings, _diagnostics = _render_regions_with_diagnostics(image, translated)

    assert translated[0].translation_status == "translated"
    assert translated[0].geometry_safe is False
    assert translated[0].render_status == "readable_only"
    assert output.tobytes() == image.tobytes()


def test_preserved_source_is_not_reported_as_source_text_leak() -> None:
    region = _region(_line("Constitution of the United States and its original text"))
    region.translation_status = "uncertain"
    region.preserve_original = True
    region.translated_text = ""

    assert _source_language_leak_warnings([region], "ru") == []


def test_auto_russian_to_russian_is_preserved_without_provider_call() -> None:
    image = Image.new("RGB", (900, 180), (24, 24, 24))
    region = _region(_line("Какой источник кадров маскота закладываем в реализацию?"))
    provider = SpyProvider()

    translated = _translate_regions([region], image, "auto", "ru", provider, ImageTranslationOptions())

    assert provider.calls == []
    assert translated[0].preserve_original is True
    output = _render_regions(image, translated)
    assert ImageChops.difference(image, output).getbbox() is None


def test_embedded_sprite_sheet_term_stays_unchanged() -> None:
    image = Image.new("RGB", (1000, 180), (24, 24, 24))
    region = _region(_line("Реализация ожидает sprite sheet PNG по заданной сетке"))
    provider = SpyProvider()

    translated = _translate_regions([region], image, "auto", "ru", provider, ImageTranslationOptions())

    assert provider.calls == []
    assert translated[0].preserve_original is True


def test_foreign_sentence_is_translated_but_target_language_line_is_not() -> None:
    image = Image.new("RGB", (1100, 240), (24, 24, 24))
    region = _region(
        _line("Настройки проекта", 20),
        _line("Create a new animation for the mascot", 60),
    )
    provider = SpyProvider()

    translated = _translate_regions([region], image, "auto", "ru", provider, ImageTranslationOptions())

    assert len(provider.calls) == 1
    assert "Create a new animation" in provider.calls[0][0]
    assert all("Настройки проекта" not in call[0] for call in provider.calls)


def test_spatially_overlapping_cross_script_ocr_words_do_not_duplicate() -> None:
    primary = [OCRWord("маскота", 10, 10, 80, 20, 55.0, "windows")]
    secondary = [OCRWord("MaCkoTa", 10, 10, 80, 20, 95.0, "secondary")]

    merged = _merge_word_sets(primary, secondary)

    assert len(merged) == 1
    assert merged[0].text == "маскота"


def test_pseudo_latin_russian_ocr_is_never_sent_to_translation() -> None:
    image = Image.new("RGB", (1200, 220), (24, 24, 24))
    garbage = "MaCckoTa 3akaAbIBaeM B 1of2 x 1 Mogrorosute PexomeHayeMbii oxwgaer"
    region = _region(_line(garbage))
    provider = SpyProvider()

    translated = _translate_regions([region], image, "auto", "ru", provider, ImageTranslationOptions())

    assert provider.calls == []
    assert translated[0].preserve_original is True
    assert translated[0].language_decision is not None
    assert translated[0].language_decision.reason in {"ocr_pseudo_language", "ocr_case_artifacts"}
    reading_text = _build_reading_preview_text(translated)
    assert garbage not in reading_text
    assert "надёжно распознать" in reading_text


def test_language_neutral_ocr_score_rejects_digit_glued_korean_noise() -> None:
    russian = [
        OCRWord(word, index * 70, 10, 64, 18, 78.0, "rus")
        for index, word in enumerate("Какой источник кадров маскота нужен для реализации".split())
    ]
    noise = [
        OCRWord(token, index * 80, 10, 74, 18, 90.0, "kor")
        for index, token in enumerate(["사메서02", "바때120000", "재200개", "여기1901", "다10603"])
    ]

    assert _ocr_words_score_for_lang(russian, "auto") > _ocr_words_score_for_lang(noise, "auto")


def test_same_language_decision_supports_non_cyrillic_targets() -> None:
    german = _language_decision("Diese Einstellungen sind bereits auf Deutsch.", "auto", "de")
    japanese = _language_decision("この設定はすでに日本語です。", "auto", "ja")

    assert german.should_translate is False
    assert japanese.should_translate is False


def test_preserved_english_terms_do_not_revert_valid_russian_translation() -> None:
    source = "Turn code into editable design with Figma Code Connect templates"
    translated = "Превратите код в редактируемый дизайн с помощью Figma Code Connect templates"

    assert _translation_safety_issue(source, translated, "ru") is None


def test_short_russian_navigation_labels_are_not_rejected_by_langdetect() -> None:
    assert _translation_safety_issue(
        "Section. 2. Section. 3.", "Раздел. 2. Раздел. 3.", "ru",
    ) is None


def test_hyphenated_russian_place_name_is_not_mixed_script_artifact() -> None:
    assert _translation_safety_issue("New Hampshire", "Нью-Гэмпшир", "ru") is None


def test_partial_source_language_tail_is_rejected_for_line_mirror() -> None:
    source = "Use this skill alongside figma-use when implementing a complete application page"
    untranslated = "Используйте этот навык. Use this skill alongside figma-use when implementing a complete application page"

    assert _translation_safety_issue(source, untranslated, "ru") == "source_text_leak"


def test_bundled_english_document_fixture_keeps_its_russian_title_contract() -> None:
    with Image.open("test_images/input/Input.png") as source:
        fixture = _known_test_fallback(source.convert("RGB"))

    assert fixture is not None
    _words, _lines, regions = fixture
    assert regions[0].preserve_original is True
    assert regions[0].source_lang == "ru"
    assert all(region.translated_text for region in regions[1:])


def test_ui_layout_splits_sidebar_and_main_content_before_region_grouping() -> None:
    # One deliberately bad OCR line: it contains text from two UI columns.
    words = [
        OCRWord("Плагины", 18, 120, 70, 18, 95.0, "test"),
        OCRWord("Figma", 690, 120, 54, 18, 95.0, "test"),
        OCRWord("Generate", 752, 120, 76, 18, 95.0, "test"),
        OCRWord("Design", 836, 120, 58, 18, 95.0, "test"),
    ]
    bad_line = TextLine(words=words, text="Плагины Figma Generate Design", x=18, y=120, w=876, h=18)

    lines, diagnostics = _split_ui_line_columns([bad_line], ImageTranslationOptions(ui_quality=True))

    assert diagnostics["ui_column_splits"] == 1
    assert [line.text for line in lines] == ["Плагины", "Figma Generate Design"]
    assert lines[0].x + lines[0].w < lines[1].x


def test_ui_renderer_preserves_translation_that_cannot_fit_original_slot() -> None:
    image = Image.new("RGB", (300, 80), (24, 24, 24))
    region = _region(_line("Create", 20))
    region.w = 46
    region.lines[0].w = 46
    region.translated_text = "Очень длинный перевод, который не помещается в исходную строку"

    assert _ui_render_is_safe(region, image, ImageTranslationOptions(ui_quality=True, ui_min_font_size=8)) is False


def test_overlay_translation_is_not_reverted_only_because_the_original_slot_is_narrow() -> None:
    image = Image.new("RGB", (300, 100), (24, 24, 24))
    region = _region(_line("Create", 20))
    region.w = 46
    region.lines[0].w = 46
    provider = SpyProvider()

    translated = _translate_regions([region], image, "auto", "ru", provider, ImageTranslationOptions())

    assert translated[0].translation_status == "translated"
    assert translated[0].preserve_original is False


def test_renderer_clears_the_entire_source_line_before_drawing_translation() -> None:
    image = Image.new("RGB", (260, 80), "white")
    ImageDraw.Draw(image).rectangle((108, 20, 122, 36), fill="black")
    line = TextLine(
        words=[OCRWord("Original", 20, 20, 110, 18, 95.0, "test")],
        text="Original", x=20, y=20, w=110, h=18, baseline_y=35,
    )
    region = TextRegion(
        lines=[line], source_text="Original", translated_text="Я", x=20, y=20,
        w=110, h=18, confidence=95.0, quality_score=0.95,
    )

    output = _render_regions(image, [region])

    assert output.getpixel((116, 28)) == (255, 255, 255)


def test_ui_layout_drops_numeric_icon_ocr_without_dropping_heading_counts() -> None:
    icon_words = [
        OCRWord("2", 690, 100, 12, 18, 88.0, "test"),
        OCRWord("Figma", 715, 100, 54, 18, 95.0, "test"),
        OCRWord("Generate", 777, 100, 76, 18, 95.0, "test"),
    ]
    icon_line = TextLine(words=icon_words, text="2 Figma Generate", x=690, y=100, w=163, h=18)

    lines, _diagnostics = _split_ui_line_columns([icon_line], ImageTranslationOptions(ui_quality=True))

    assert lines[0].text == "Figma Generate"
    assert lines[0].x == 715


def test_short_control_ocr_fragment_is_never_translated() -> None:
    decision = _language_decision("ох - ao x", "auto", "ru")

    assert decision.should_translate is False
    assert decision.reason == "non_translatable"


def test_auto_ocr_does_not_prioritize_the_output_language() -> None:
    options = ImageTranslationOptions(target_language_hint="ru")

    wave = _ocr_language_wave("auto", options)

    assert wave[:2] == ["en", "ru"]


class SourceEchoProvider:
    name = "source-echo"

    def translate(self, text: str, source: str, target: str) -> str:
        return text


def test_source_echo_marks_the_entire_block_uncertain_without_repainting() -> None:
    image = Image.new("RGB", (900, 180), (24, 24, 24))
    region = _region(_line("Create a reliable translation result"))

    with pytest.raises(TranslationUnavailableError) as error:
        _translate_regions([region], image, "auto", "ru", SourceEchoProvider(), ImageTranslationOptions())

    assert error.value.reason == "provider_returned_source"
    assert region.translation_status == "uncertain"
    assert region.preserve_original is True
    assert region.translated_text == ""
    assert ImageChops.difference(image, _render_regions(image, [region])).getbbox() is None


class PartialProvider:
    name = "partial"

    def translate(self, text: str, source: str, target: str) -> str:
        if "Create" in text:
            return "Создайте надёжный результат перевода"
        return text


def test_partial_result_marks_only_failed_regions_and_keeps_verified_translation() -> None:
    image = Image.new("RGB", (1000, 260), (24, 24, 24))
    regions = [
        _region(_line("Create a reliable translation result", 20)),
        _region(_line("Use a second provider when it fails", 80)),
    ]

    translated = _translate_regions(regions, image, "auto", "ru", PartialProvider(), ImageTranslationOptions())

    assert translated[0].translation_status == "translated"
    assert translated[0].preserve_original is False
    assert translated[1].translation_status == "uncertain"
    assert translated[1].preserve_original is True
    assert translated[1].status_reason == "provider_returned_source"


def test_roman_heading_sends_only_the_label_to_provider_and_restores_number() -> None:
    image = Image.new("RGB", (600, 100), "white")
    provider = SpyProvider()
    region = _region(_line("Article. I."))

    translated = _translate_regions([region], image, "en", "ru", provider, ImageTranslationOptions())

    assert provider.calls[0][0] == "Article"
    assert translated[0].translated_text.endswith(". I.")


class MixedTailProvider:
    name = "mixed-tail"

    def translate(self, text: str, source: str, target: str) -> str:
        return "Переведенное начало of that State in which he shall be"


def test_partial_source_language_tail_marks_the_paragraph_uncertain() -> None:
    image = Image.new("RGB", (1000, 180), "white")
    region = _region(
        _line("The representative shall be elected", 20),
        _line("of that State in which he shall be", 48),
    )

    with pytest.raises(TranslationUnavailableError) as error:
        _translate_regions([region], image, "en", "ru", MixedTailProvider(), ImageTranslationOptions())

    assert error.value.reason == "source_text_leak"
    assert region.translation_status == "uncertain"
    assert region.preserve_original is True
    assert region.status_reason == "source_text_leak"
