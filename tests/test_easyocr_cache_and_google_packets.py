from __future__ import annotations

import sys
import threading
from types import SimpleNamespace

from lingo.core.easyocr_manager import EasyOcrManager
from PIL import Image

from lingo.core.image_translator import (
    EasyOcrProvider,
    ImageTranslationOptions,
    OCRWord,
    OcrAttempt,
    OcrProviderResult,
    TesseractOcrProvider,
    TextLine,
    TextRegion,
    WindowsOcrProvider,
    _choose_ocr_words,
    _clamp_regions_to_page_zones,
    _infer_page_zone_boundaries,
    _prepare_easyocr_image,
    _refine_coordinate_document_regions,
    _split_lines_by_page_zones,
    _split_google_context_packets,
    _translate_contextual_text,
    _batch_provider_source,
    LanguageDecision,
)
from lingo.core.translate_providers import GoogleProvider


class _FakeReader:
    created: list[tuple[str, ...]] = []

    def __init__(self, languages, **_kwargs) -> None:
        self.languages = tuple(languages)
        self.created.append(self.languages)

    def readtext(self, image, **_kwargs):
        return [(image, self.languages, 1.0)]


def test_easyocr_default_reader_is_created_once_and_reused(monkeypatch) -> None:
    _FakeReader.created = []
    monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=_FakeReader))
    manager = EasyOcrManager()

    assert manager.warm_up_async("auto") is True
    first = manager.reader_for_worker("auto")
    second = manager.reader_for_worker("en")

    assert first is second
    assert _FakeReader.created == [("en", "ru")]
    assert manager.state("auto").status == "ready"


def test_easyocr_lazy_language_slot_initializes_once(monkeypatch) -> None:
    _FakeReader.created = []
    monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=_FakeReader))
    manager = EasyOcrManager()

    assert manager.warm_up_async("ja") is True
    assert manager.warm_up_async("ja") is False
    reader = manager.reader_for_worker("ja")

    assert reader.languages == ("ja", "en")
    assert _FakeReader.created == [("ja", "en")]


def test_easyocr_reader_access_waits_for_the_background_initializer(monkeypatch) -> None:
    started = threading.Event()
    release = threading.Event()

    class DelayedReader(_FakeReader):
        def __init__(self, languages, **kwargs) -> None:
            started.set()
            assert release.wait(1)
            super().__init__(languages, **kwargs)

    monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=DelayedReader))
    manager = EasyOcrManager()
    manager.warm_up_async("auto")
    assert started.wait(1)
    assert manager.state("auto").status == "loading"
    release.set()
    assert manager.reader_for_worker("auto").languages == ("en", "ru")


def test_easyocr_failed_initialization_is_reported(monkeypatch) -> None:
    class BrokenReader:
        def __init__(self, *_args, **_kwargs) -> None:
            raise OSError("weights unavailable")

    monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=BrokenReader))
    manager = EasyOcrManager()
    manager.warm_up_async("auto")
    try:
        manager.reader_for_worker("auto")
    except RuntimeError as exc:
        assert "weights unavailable" in str(exc)
    else:
        raise AssertionError("Reader failure must reach the caller")
    assert manager.state("auto").status == "failed"


def test_reference_image_is_not_upscaled_for_easyocr() -> None:
    image = Image.new("RGB", (699, 672), "white")

    assert _prepare_easyocr_image(image).size == image.size


def test_fast_ocr_uses_tesseract_when_windows_is_empty_without_easyocr(monkeypatch) -> None:
    monkeypatch.setattr(
        WindowsOcrProvider,
        "recognize",
        lambda *_args: OcrProviderResult(
            engine="windows_ocr",
            words=[],
            attempts=[OcrAttempt("windows_ocr", "auto", 0, 0, 1, 0)],
            warning="Windows OCR returned no text",
        ),
    )
    words = [OCRWord("Recognized", 10, 10, 90, 20, 96.0, "tesseract") for _ in range(50)]
    monkeypatch.setattr(
        TesseractOcrProvider,
        "recognize",
        lambda *_args: OcrProviderResult(
            engine="tesseract",
            words=words,
            attempts=[OcrAttempt("tesseract", "eng+rus", 96, 500, 1, len(words))],
            language_attempt="auto",
        ),
    )
    monkeypatch.setattr(
        EasyOcrProvider,
        "recognize",
        lambda *_args: (_ for _ in ()).throw(AssertionError("EasyOCR must not run on the fast path")),
    )

    selected, _windows, tesseract, easy, engine, _attempts, _warnings, diagnostics = _choose_ocr_words(
        Image.new("RGB", (699, 672), "white"),
        "auto",
        ImageTranslationOptions(allow_easyocr_fallback=False),
    )

    assert selected == words
    assert tesseract == words
    assert easy == []
    assert engine == "tesseract"
    assert diagnostics["easyocr_invoked"] is False


class _RecordingGoogle(GoogleProvider):
    def __init__(self) -> None:
        self.calls: list[str] = []

    def translate(self, text: str, source: str, target: str) -> str:
        self.calls.append(text)
        return f"ru:{text}"


class _PremiumProvider:
    name = "DeepL"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def translate(self, text: str, source: str, target: str) -> str:
        self.calls.append(text)
        return f"premium:{text}"


class _BatchGoogle(GoogleProvider):
    def __init__(self, corrupt_index: int | None = None) -> None:
        self.calls: list[str] = []
        self.corrupt_index = corrupt_index

    def _translate_direct(self, text, source, target, logger, timeout_seconds=8.0, allow_fallback=True):
        self.calls.append(text)
        translated = text.replace("label", "перевод")
        if self.corrupt_index is not None:
            translated = translated.replace(f"[[END{self.corrupt_index:04d}]]", "")
        return translated


def test_google_batch_translates_27_regions_in_at_most_two_requests() -> None:
    provider = _BatchGoogle()
    texts = [f"label {index}" for index in range(27)]

    result = provider.translate_many(texts, "en", "ru", use_cache=False, max_chars=4000, max_requests=2)

    assert result.request_count <= 2
    assert len(provider.calls) <= 2
    assert result.errors == {}
    assert all(value.startswith("перевод") for value in result.translations)


def test_corrupted_batch_marker_only_rejects_its_region() -> None:
    provider = _BatchGoogle(corrupt_index=1)

    result = provider.translate_many(
        ["label zero", "label one", "label two"],
        "en",
        "ru",
        use_cache=False,
    )

    assert result.translations[0] == "перевод zero"
    assert result.translations[1] == ""
    assert result.translations[2] == "перевод two"
    assert result.errors == {1: "batch_marker_missing"}


def test_google_batch_prefers_bounded_mobile_route_without_exceeding_request_budget(monkeypatch) -> None:
    class Response:
        def __init__(self, status_code: int, payload, text: str = "") -> None:
            self.status_code = status_code
            self._payload = payload
            self.text = text

        def json(self):
            return self._payload

    class Session:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get(self, url, **_kwargs):
            self.calls.append(url)
            if "translate.googleapis.com" in url:
                return Response(429, [])
            return Response(200, [], '<div class="result-container">переведённый текст</div>')

    session = Session()
    provider = GoogleProvider()
    provider._google_cooldown_until = 0
    monkeypatch.setattr(provider, "_http_session", lambda _requests: session)

    result = provider.translate_many(
        ["source text"], "en", "ru", use_cache=False, max_requests=2,
    )

    assert result.translations == ["переведённый текст"]
    assert result.errors == {}
    assert result.request_count == 1
    assert session.calls == ["https://translate.google.com/m"]


def test_google_reports_rate_limit_when_both_bounded_endpoints_are_blocked(monkeypatch) -> None:
    class Response:
        status_code = 429
        text = ""

        @staticmethod
        def json():
            return []

    class Session:
        @staticmethod
        def get(_url, **_kwargs):
            return Response()

    provider = GoogleProvider()
    provider._google_cooldown_until = 0
    monkeypatch.setattr(provider, "_http_session", lambda _requests: Session())

    result = provider.translate_many(
        ["source text"], "en", "ru", use_cache=False, max_requests=2,
    )

    assert result.translations == [""]
    assert result.errors == {0: "provider_rate_limited"}
    assert result.request_count == 2


def test_google_reserves_deadline_for_second_visual_packet() -> None:
    class TimedGoogle(GoogleProvider):
        def __init__(self) -> None:
            self.timeouts: list[float] = []

        def _translate_direct(self, text, source, target, logger, timeout_seconds=8.0, allow_fallback=True):
            self.timeouts.append(timeout_seconds)
            return text

    provider = TimedGoogle()
    result = provider.translate_many(
        ["a" * 200, "b" * 200], "en", "ru", use_cache=False, max_chars=300,
        max_requests=2, timeout_seconds=4.0,
    )

    assert result.errors == {}
    assert len(provider.timeouts) == 2
    assert provider.timeouts[0] < 2.1


def test_short_false_latin_language_label_uses_document_transport_language() -> None:
    decision = LanguageDecision("ro", 0.99, "latin", True, "detected_foreign_language")
    assert _batch_provider_source(decision, "auto", ("en", 0.98), "Georgia") == "en"
    assert _batch_provider_source(decision, "auto", ("en", 0.98), "A long Romanian paragraph " * 20) == "ro"


def test_google_context_is_split_into_six_line_packets() -> None:
    text = "\n".join(f"line {index}" for index in range(13))
    provider = _RecordingGoogle()

    translated = _translate_contextual_text(text, "en", "ru", provider, {})

    assert [len(packet.splitlines()) for packet in provider.calls] == [6, 6, 1]
    assert translated.startswith("ru:line 0")
    assert translated.endswith("ru:line 12")
    assert _split_google_context_packets(text) == provider.calls


def test_premium_provider_keeps_a_single_context_request() -> None:
    text = "\n".join(f"line {index}" for index in range(13))
    provider = _PremiumProvider()

    translated = _translate_contextual_text(text, "en", "ru", provider, {})
    assert translated.startswith("premium:line 0")
    assert translated.endswith("line 12")
    assert provider.calls == [text]


def _spatial_line(text: str, x: int, y: int, width: int = 90) -> TextLine:
    word = OCRWord(text, x, y, width, 18, 95.0, "test")
    return TextLine(words=[word], text=text, x=x, y=y, w=width, h=18, baseline_y=y + 15)


def test_sidebar_zones_are_detected_before_context_grouping() -> None:
    image = Image.new("RGB", (1000, 700), "white")
    lines = [
        *[_spatial_line(f"left{index}", 28, 40 + index * 30, 105) for index in range(3)],
        *[_spatial_line(f"main{index}", 230, 40 + index * 30, 380) for index in range(3)],
        *[_spatial_line(f"right{index}", 890, 40 + index * 30, 78) for index in range(3)],
    ]

    zones = _infer_page_zone_boundaries(lines, image)
    split, _ = _split_lines_by_page_zones(lines, image)

    assert [zone[0] for zone in zones] == ["sidebar_left", "main", "sidebar_right"]
    assert {line.zone_id for line in split if line.text.startswith("left")} == {"sidebar_left"}
    assert {line.zone_id for line in split if line.text.startswith("main")} == {"main"}
    assert {line.zone_id for line in split if line.text.startswith("right")} == {"sidebar_right"}


def test_mixed_zone_region_is_split_and_bounds_follow_its_lines() -> None:
    image = Image.new("RGB", (1000, 700), "white")
    main = _spatial_line("main content", 230, 200, 360)
    side = _spatial_line("sidebar label", 900, 200, 70)
    main.zone_id = "main"
    side.zone_id = "sidebar_right"
    region = TextRegion(lines=[main, side], source_text="main content\nsidebar label", x=0, y=200, w=1000, h=18, zone_id="main")

    refined = _refine_coordinate_document_regions([region], image, "en")
    clamped = _clamp_regions_to_page_zones(
        refined,
        [("sidebar_left", 0, 170), ("main", 170, 850), ("sidebar_right", 850, 1000)],
        image,
    )

    assert len(clamped) == 2
    assert all({line.zone_id for line in item.lines} == {item.zone_id} for item in clamped)
    assert sorted((item.x, item.w) for item in clamped) == [(230, 360), (900, 70)]
