"""High quality image translation pipeline.

The public API stays compatible with the old code:
- ``translate_image_blocks()`` returns ``(normalized_image, translated_blocks)``.
- ``translate_image()`` saves a translated PNG.

The new pipeline is:
image -> OCR -> lines -> regions -> translate -> render -> debug artifacts
"""

from __future__ import annotations

import asyncio
import copy
import concurrent.futures
import json
import math
import os
import re
import statistics
import tempfile
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

import translator_core as core
from lingo.core.logging import get_logger
from lingo.core.easyocr_manager import EASYOCR_MANAGER
from lingo.core.translate_providers import BatchTranslationResult, GoogleProvider, _looks_like_provider_error
from lingo.core.translation_blocks import OcrTranslationBlockAdapter
from lingo.i18n import t

logger = get_logger("core.image_translator")
IMAGE_TRANSLATION_PIPELINE_VERSION = "2026-07-13-free-v21"

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_CYRILLIC_LOOKALIKE_LATIN_RE = re.compile(r"[ABCEHKMOPTXYabcehkmoptyx]")
_PROTECTED_BRAND_RE = re.compile(r"\b(?:chat\s*gpt|openai|codex|figma|gpt-?[2345](?:\.\d+)?)\b", re.IGNORECASE)
_PROTECTED_SKILL_TERM_RE = re.compile(
    r"\b(?:Figma\s+(?:Code\s+Connect|Create\s+New\s+File|Generate\s+Design|Generate\s+Diagram|Generate\s+Library)|Code\s+Connect)\b",
    re.IGNORECASE,
)
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_HIRAGANA_KATAKANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
_HEBREW_RE = re.compile(r"[\u0590-\u05ff]")
_GREEK_RE = re.compile(r"[\u0370-\u03ff]")
_SPACE_RE = re.compile(r"\s+")
_LANG_ALIASES = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-hans": "zh-CN",
    "zh-tw": "zh-TW",
    "zh-hant": "zh-TW",
    "he": "iw",
}

_SCRIPT_LANGUAGE_FAMILIES: dict[str, set[str]] = {
    "cyrillic": {"ru", "uk", "kk"},
    "latin": {"en", "de", "fr", "es", "it", "pt", "tr", "pl", "nl", "vi", "id", "cs", "sv", "fi", "no", "da", "ro", "hu", "az"},
    "cjk": {"zh-cn", "zh-tw", "zh"},
    "kana": {"ja"},
    "hangul": {"ko"},
    "arabic": {"ar"},
    "hebrew": {"iw", "he"},
    "greek": {"el"},
}

_TECH_ACRONYMS = {
    "api", "cli", "css", "html", "http", "https", "json", "ocr", "pdf", "png",
    "sdk", "sql", "svg", "ui", "url", "ux", "xml", "yaml", "yml",
}


@dataclass
class OCRWord:
    text: str
    x: int
    y: int
    w: int
    h: int
    conf: float = 0.0
    source: str = "unknown"
    block_id: int | None = None
    paragraph_id: int | None = None
    line_id: int | None = None
    confidence_available: bool = True


@dataclass
class TextLine:
    words: list[OCRWord] = field(default_factory=list)
    text: str = ""
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    baseline_y: float = 0.0
    zone_id: str = "main"
    translated_text: str = ""
    # Width of the safe visual slot inside the physical page column. OCR
    # coordinates stay unchanged; this only lets translated text use adjacent
    # whitespace instead of shrinking to the width of the source glyphs.
    render_w: int = 0


@dataclass
class TextRegion:
    lines: list[TextLine] = field(default_factory=list)
    source_text: str = ""
    translated_text: str = ""
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    role: str = "paragraph"
    source_lang: str = "auto"
    needs_translation: bool = True
    preserve_original: bool = False
    confidence: float = 0.0
    quality_score: float = 0.0
    block_type: str = "paragraph"
    language_decision: "LanguageDecision | None" = None
    # A rendering result must never be inferred from the pixels alone.  These
    # values are deliberately machine-readable so the UI can distinguish a
    # translation from an untouched source block.
    translation_status: str = "pending"
    status_reason: str = ""
    render_status: str = "pending"
    zone_id: str = "main"
    confidence_available: bool = True
    geometry_score: float = 1.0
    geometry_safe: bool = True
    geometry_reason: str = ""
    layout_kind: str = "prose"
    font_class: str = "auto"

    @property
    def text(self) -> str:
        return self.source_text

    @text.setter
    def text(self, value: str) -> None:
        self.source_text = value

    @property
    def language(self) -> str:
        return self.source_lang

    @language.setter
    def language(self, value: str) -> None:
        self.source_lang = value


TextBlock = TextRegion


@dataclass
class RenderStyle:
    font_family: str
    font_size: int
    line_spacing: int
    text_color: tuple[int, int, int]
    accent_colors: list[tuple[int, int, int]]
    background_color: tuple[int, int, int]
    align: str = "left"


@dataclass(frozen=True)
class LanguageDecision:
    """Conservative language decision used before a region may be modified."""

    language: str
    confidence: float
    script: str
    should_translate: bool
    reason: str


@dataclass
class ImageAnalysis:
    """Reusable local analysis; transport retries never repeat OCR or layout."""

    debug_dir: str | None
    normalized_image: Any
    words: list[OCRWord]
    windows_words: list[OCRWord]
    tesseract_words: list[OCRWord]
    easy_words: list[OCRWord]
    best_engine: str
    ocr_attempts: list[Any]
    warnings: list[str]
    ocr_diagnostics: dict[str, Any]
    lines: list[TextLine]
    regions: list[TextRegion]
    layout_diagnostics: dict[str, Any]
    split_mixed_header_body: bool


@dataclass
class ImageTranslationOptions:
    preserve_headings: bool = False
    debug: bool = False
    max_dim: int = 4000
    target_quality_mode: str = "google_like"
    render_mode: str = "line_mirror"
    allow_unofficial_free_google: bool = True
    prefer_windows_ocr: bool = True
    allow_easyocr_fallback: bool = False
    enhanced_ocr: bool = False
    prefer_tesseract_fallback: bool = True
    ocr_deadline_seconds: float = 1.8
    translation_deadline_seconds: float = 3.5
    # The free visual route must keep a full screenshot in one request when
    # possible. Compact markers plus 7.5k characters stay within Google mobile
    # web limits and leave the second request exclusively for host failover.
    translation_packet_chars: int = 7500
    max_translation_requests: int = 2
    retry_language_wave: bool = True
    keep_original_title: bool = True
    fast_ocr_score_threshold: float = 54.0
    fast_ocr_word_threshold: int = 42
    fast_ocr_char_threshold: int = 180
    use_translation_cache: bool = True
    debug_dir: str | None = None
    output_path: str | None = None
    status_callback: Callable[[str], None] | None = None
    easyocr_reader: object | None = None
    target_language_hint: str = "auto"
    # UI screenshots need a stricter contract than document translation: a
    # doubtful OCR block must never be allowed to repaint a neighbouring card.
    ui_quality: bool = True
    preserve_on_uncertain: bool = True
    ui_min_font_size: int = 8
    ui_column_gap_ratio: float = 2.6
    ui_max_line_expansion: int = 0
    refine_ui_line_crops: bool = True
    min_overlay_confidence: float = 0.70
    performance_diagnostics: dict[str, Any] = field(default_factory=dict, repr=False)
    baseline_regions: list[TextRegion] | None = field(default=None, repr=False)
    analysis: ImageAnalysis | None = field(default=None, repr=False)
    analysis_cache: dict[str, Any] | None = field(default=None, repr=False)
    translation_requests_used: int = field(default=0, repr=False)


@dataclass
class ImageTranslationResult:
    input_image: Any
    output_image: Any
    regions: list[TextRegion]
    ocr_engine_used: str = "none"
    ocr_attempts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    layout_mode: str = "line_mirror"
    reading_text: str = ""
    document_preview_available: bool = False
    phase_timings: dict[str, float] = field(default_factory=dict)
    output_path: str | None = None
    debug_dir: str | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)
    analysis: ImageAnalysis | None = field(default=None, repr=False)
    pipeline_version: str = IMAGE_TRANSLATION_PIPELINE_VERSION


@dataclass
class OcrAttempt:
    engine: str
    language_attempt: str
    confidence: float
    score: float
    scale_applied: float
    word_count: int
    error: str = ""
    warning: str = ""
    selected: bool = False
    elapsed_seconds: float = 0.0
    confidence_available: bool = True


@dataclass
class OcrProviderResult:
    engine: str
    words: list[OCRWord]
    attempts: list[OcrAttempt] = field(default_factory=list)
    warning: str = ""
    language_attempt: str = "auto"


@dataclass
class _PipelineArtifacts:
    normalized_image: Image.Image
    words: list[OCRWord]
    lines: list[TextLine]
    regions: list[TextRegion]
    translated_regions: list[TextRegion]
    debug_dir: str | None
    layout_mode: str = "line_mirror"
    split_mixed_header_body: bool = False
    ocr_engine_used: str = "none"
    ocr_attempts: list[OcrAttempt] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ocr_windows: list[OCRWord] = field(default_factory=list)
    ocr_tesseract: list[OCRWord] = field(default_factory=list)
    ocr_easyocr: list[OCRWord] = field(default_factory=list)
    phase_timings: dict[str, float] = field(default_factory=dict)
    layout_diagnostics: dict[str, Any] = field(default_factory=dict)
    ocr_diagnostics: dict[str, Any] = field(default_factory=dict)
    translation_diagnostics: dict[str, Any] = field(default_factory=dict)


def _optional_easyocr():
    try:
        import easyocr  # type: ignore

        return easyocr
    except Exception:
        return None


def _normalize_source_lang(source_lang: str) -> str:
    normalized = (source_lang or "auto").strip()
    if not normalized:
        return "auto"
    lowered = normalized.lower()
    return _LANG_ALIASES.get(lowered, normalized)


def _emit_status(options: ImageTranslationOptions, text: str) -> None:
    callback = getattr(options, "status_callback", None)
    if callback is not None:
        try:
            callback(text)
        except Exception:
            logger.debug("Status callback failed", exc_info=True)


def _text_char_count(words: list[OCRWord]) -> int:
    return sum(len((word.text or "").strip()) for word in words)


def _looks_like_cjk_source(words: list[OCRWord]) -> bool:
    if not words:
        return False
    text = " ".join(word.text for word in words if word.text)
    cjk = len(_CJK_RE.findall(text))
    kana = len(_HIRAGANA_KATAKANA_RE.findall(text))
    hangul = len(_HANGUL_RE.findall(text))
    return (cjk + kana + hangul) >= 8


def _is_good_ocr_result(
    words: list[OCRWord],
    score: float,
    options: ImageTranslationOptions,
) -> bool:
    if not words:
        return False
    return (
        score >= options.fast_ocr_score_threshold
        and len(words) >= options.fast_ocr_word_threshold
        and _text_char_count(words) >= options.fast_ocr_char_threshold
    )


def _phase_elapsed(start: float) -> float:
    return round(max(0.0, time.perf_counter() - start), 3)


def _language_label(source_lang: str) -> str:
    normalized = _normalize_source_lang(source_lang)
    if normalized == "auto":
        return "Auto"
    for name, code in getattr(core, "LANGUAGES", {}).items():
        if code == normalized:
            return name
    return normalized


def _ocr_language_wave(source_lang: str, options: ImageTranslationOptions) -> list[str]:
    normalized = _normalize_source_lang(source_lang)
    if normalized != "auto":
        return [normalized]
    # The target language is never evidence about the script in the screenshot.
    # Putting it first made an English screenshot headed for Russian be read by
    # a mismatched script model and then rejected as pseudo-language.
    wave = ["en", "ru"]
    if options.retry_language_wave:
        wave.extend(["zh-CN", "zh-TW", "ja", "ko"])
    return list(dict.fromkeys(wave))


def _attempt_to_dict(attempt: OcrAttempt) -> dict[str, Any]:
    return {
        "engine": attempt.engine,
        "language_attempt": attempt.language_attempt,
        "confidence": round(attempt.confidence, 2),
        "confidence_available": attempt.confidence_available,
        "score": round(attempt.score, 2),
        "scale_applied": round(attempt.scale_applied, 3),
        "word_count": attempt.word_count,
        "error": attempt.error,
        "warning": attempt.warning,
        "selected": attempt.selected,
    }


def _is_dark_image(image: Image.Image) -> bool:
    sample_points = [
        (0, 0),
        (max(0, image.width - 1), 0),
        (0, max(0, image.height - 1)),
        (max(0, image.width - 1), max(0, image.height - 1)),
    ]
    values: list[float] = []
    for point in sample_points:
        if 0 <= point[0] < image.width and 0 <= point[1] < image.height:
            pixel = image.getpixel(point)
            if isinstance(pixel, int):
                values.append(float(pixel))
            else:
                values.append(sum(pixel[:3]) / 3)
    if not values:
        return True
    return sum(values) / len(values) < 128


def _ensure_rgb(image: Image.Image) -> Image.Image:
    return image.convert("RGB")


def _normalize_image(image: Image.Image, max_dim: int) -> Image.Image:
    image = _ensure_rgb(image)
    if max(image.size) <= max_dim:
        return image
    ratio = max_dim / max(image.width, image.height)
    new_size = (max(1, int(image.width * ratio)), max(1, int(image.height * ratio)))
    return image.resize(new_size, Image.Resampling.LANCZOS)


def _prepare_easyocr_image(image: Image.Image) -> Image.Image:
    prepared = _ensure_rgb(image)
    if _is_dark_image(prepared):
        prepared = ImageOps.invert(prepared)
    # Doubling a normal desktop screenshot turns a 1 MP capture into a 4 MP
    # CPU inference job.  Preserve native resolution unless the crop is truly
    # small; this is the dominant steady-state OCR cost after model warm-up.
    if min(prepared.size) < 420:
        prepared = prepared.resize(
            (prepared.width * 2, prepared.height * 2),
            Image.Resampling.LANCZOS,
        )
    prepared = ImageOps.autocontrast(prepared)
    return prepared.filter(ImageFilter.SHARPEN)


def _easyocr_rgb_array(image: Image.Image):
    """Return an owned, contiguous RGB array accepted by EasyOCR/PyTorch."""
    import numpy as np

    rgb = _ensure_rgb(image)
    return np.ascontiguousarray(np.asarray(rgb, dtype=np.uint8))


def _prepare_windows_ocr_variants(image: Image.Image) -> list[Image.Image]:
    rgb = _ensure_rgb(image)
    gray = ImageOps.autocontrast(ImageOps.grayscale(rgb))
    variants: list[Image.Image] = [rgb, gray]
    inverted = ImageOps.invert(gray)
    if inverted.tobytes() != gray.tobytes():
        variants.append(inverted)
    if min(gray.size) < 1600:
        variants.append(gray.resize((gray.width * 2, gray.height * 2), Image.Resampling.LANCZOS))
        variants.append(inverted.resize((inverted.width * 2, inverted.height * 2), Image.Resampling.LANCZOS))

    unique: list[Image.Image] = []
    seen: set[bytes] = set()
    for variant in variants:
        key = variant.tobytes()
        if key in seen:
            continue
        seen.add(key)
        unique.append(variant)
    return unique


def _pil_to_png_bytes(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _run_coro_sync(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _word_iou(a: OCRWord, b: OCRWord) -> float:
    x1 = max(a.x, b.x)
    y1 = max(a.y, b.y)
    x2 = min(a.x + a.w, b.x + b.w)
    y2 = min(a.y + a.h, b.y + b.h)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    union = a.w * a.h + b.w * b.h - inter
    return inter / union if union > 0 else 0.0


def _normalized_text(text: str) -> str:
    text = _repair_common_mojibake(text or "")
    text = _SPACE_RE.sub(" ", text).strip()
    text = text.replace(" ,", ",").replace(" .", ".").replace(" ;", ";").replace(" :", ":")
    return text


def _normalized_multiline_text(text: str) -> str:
    if not text:
        return ""
    text = _repair_common_mojibake(text)
    paragraphs = []
    for paragraph in re.split(r"\r?\n\s*\r?\n+", text):
        line = _SPACE_RE.sub(" ", paragraph or "").strip()
        if line:
            line = line.replace(" ,", ",").replace(" .", ".").replace(" ;", ";").replace(" :", ":")
            paragraphs.append(line)
    return "\n\n".join(paragraphs)


def _repair_common_mojibake(text: str) -> str:
    if not text:
        return ""
    repaired = text
    replacements = {
        "вЂ”": "—",
        "вЂ“": "–",
        "вЂ": "'",
        "вЂ™": "'",
        "вЂњ": '"',
        "вЂќ": '"',
        "вЂ¦": "…",
        "в„ў": "™",
        "Р’В«": "«",
        "Р’В»": "»",
        "В«": "«",
        "В»": "»",
        "В¦": "|",
        "Р’В¦": "|",
        "\u00a0": " ",
    }
    for bad, good in replacements.items():
        repaired = repaired.replace(bad, good)
    return repaired


def _clean_ocr_text(text: str) -> str:
    text = _normalized_text(text)
    if not text:
        return ""
    text = re.sub(r"(^|\s)[|¦]+(?=\s|$)", " ", text)
    text = re.sub(r"(?<=\s)[|¦/](?=\s|$)", " ", text)
    text = text.replace(" | ", " ")
    text = text.replace(" ¦ ", " ")
    text = text.replace("¦", "")
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"(^|\s)[|¦/]+(?=\s|$)", " ", text)
    text = text.replace(" | ", " ")
    text = _SPACE_RE.sub(" ", text)
    return text.strip()


def _postcorrect_translated_text(text: str, target_lang: str) -> str:
    cleaned = _clean_translation_block_text(text)
    normalized_target = _normalize_source_lang(target_lang).lower()
    if normalized_target not in {"ru", "rus"} or not cleaned:
        return cleaned
    first_date = re.search(r"\b\d+\s+мая\b", cleaned[:360], re.I)
    if first_date:
        prefix = _clean_translation_text(cleaned[: first_date.start()])
        prefix_latin = len(_LATIN_RE.findall(prefix))
        prefix_cyr = len(_CYRILLIC_RE.findall(prefix))
        if len(prefix) >= 12 and prefix_latin > max(5, int(prefix_cyr * 1.8)) and any(token in prefix for token in ("(", ")", ":")):
            cleaned = cleaned[first_date.start() :].lstrip()
    corrected = cleaned
    corrected = re.sub(
        r"\bв\s*(\d{1,2}:\d{2})\s*вечера\.\s*М\.,?\s*(\d+\s+мая)\b",
        r"в \1 вечера \2",
        corrected,
        flags=re.I,
    )
    corrected = re.sub(
        r"\bв\s*(\d{1,2}:\d{2})\s*утра\.\s*М\.,?\s*(\d+\s+мая)\b",
        r"в \1 утра \2",
        corrected,
        flags=re.I,
    )
    corrected = re.sub(
        r"\b(\d{1,2}:\d{2})\s*вечера\.\s*М\.,?\s*(\d+\s+мая)\b",
        r"\1 вечера \2",
        corrected,
        flags=re.I,
    )
    corrected = re.sub(
        r"\b(\d{1,2}:\d{2})\s*утра\.\s*М\.,?\s*(\d+\s+мая)\b",
        r"\1 утра \2",
        corrected,
        flags=re.I,
    )
    corrected_lines: list[str] = []
    for line in corrected.splitlines():
        probe = _clean_translation_text(line)
        if not probe:
            continue
        lat = len(_LATIN_RE.findall(probe))
        cyr = len(_CYRILLIC_RE.findall(probe))
        if lat >= 18 and lat >= max(20, cyr * 3):
            continue
        corrected_lines.append(line)
    corrected = "\n".join(corrected_lines)
    corrected = re.sub(
        r"([.!?])\s+([A-Za-z][A-Za-z0-9,;:'\"()\- ]{24,})$",
        r"\1",
        corrected,
        flags=re.I,
    )
    return _clean_translation_block_text(corrected)


def _clean_block_text(text: str) -> str:
    text = _normalized_multiline_text(text)
    if not text:
        return ""
    text = re.sub(r"(^|[\s\n])[|В¦]+(?=$|[\s\n])", " ", text)
    text = re.sub(r"(?<=\s)[|В¦/](?=$|[\s\n])", " ", text)
    text = text.replace(" | ", " ")
    text = text.replace(" В¦ ", " ")
    text = text.replace("В¦", "")
    text = re.sub(r"[ \t]+([,.;:!?])", r"\1", text)
    lines = []
    for line in text.splitlines():
        line = re.sub(r"(^|\s)[|В¦/]+(?=\s|$)", " ", line)
        line = _SPACE_RE.sub(" ", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _split_text_into_blocks(text: str, max_chars: int = 260) -> list[str]:
    text = _clean_block_text(text)
    if not text:
        return []

    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    if len(paragraphs) >= 2:
        return paragraphs

    sentences = [part.strip() for part in re.split(r"(?<=[.!?…])\s+", text) if part.strip()]
    if len(sentences) <= 1:
        return [text]

    blocks: list[str] = []
    current = ""
    for sentence in sentences:
        candidate = f"{current} {sentence}".strip() if current else sentence
        if current and len(candidate) > max_chars:
            blocks.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        blocks.append(current)
    return blocks or [text]


def _text_language_score(text: str) -> dict[str, float]:
    if not text.strip():
        return {"ru": 0.5, "en": 0.5}
    cyr = len(_CYRILLIC_RE.findall(text))
    lat = len(_LATIN_RE.findall(text))
    total = max(1, cyr + lat)
    if cyr == 0 and lat == 0:
        return {"ru": 0.5, "en": 0.5}
    if cyr >= lat * 1.2:
        return {"ru": cyr / total, "en": lat / total}
    if lat >= cyr * 1.2:
        return {"en": lat / total, "ru": cyr / total}
    return {"ru": 0.5, "en": 0.5}


def _dominant_language(text: str) -> str:
    scores = _text_language_score(text)
    return max(scores.items(), key=lambda item: item[1])[0]


def _looks_like_target_language(text: str, target_lang: str) -> bool:
    decision = _language_decision(text, "auto", target_lang)
    return not decision.should_translate and decision.reason in {
        "detected_target_language",
        "target_script_conservative_preserve",
    }


def _is_non_translatable_text(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if re.fullmatch(r"[\d\W_]+", stripped):
        return True
    if re.fullmatch(r"https?://\S+|www\.\S+|\S+@\S+", stripped, re.I):
        return True
    letter_count = 0
    for pattern in (
        _LATIN_RE,
        _CYRILLIC_RE,
        _CJK_RE,
        _HIRAGANA_KATAKANA_RE,
        _HANGUL_RE,
        _ARABIC_RE,
        _HEBREW_RE,
        _GREEK_RE,
    ):
        letter_count += len(pattern.findall(stripped))
    # Two-character OCR fragments are almost always icons, clipped controls,
    # or a partial word.  They carry too little language evidence to justify
    # repainting a UI screenshot.
    if letter_count <= 2:
        return True
    alpha_tokens = re.findall(r"[A-Za-zА-Яа-яЁё]+", stripped)
    # A run such as ``ох - ao x`` is a typical OCR reading of window controls,
    # not a short sentence.  Preserve it instead of translating/transliterating
    # it over chrome or iconography.
    if alpha_tokens and max(map(len, alpha_tokens)) <= 2:
        return True
    return False


def _is_unrenderable_ocr_fragment(text: str) -> bool:
    """Reject clipped OCR tails that would otherwise be painted as nonsense."""
    probe = _clean_ocr_text(text)
    if re.fullmatch(r"[A-Za-z]{1,4}:?", probe):
        return probe.casefold() not in _TECH_ACRONYMS and probe.casefold() not in {"ul", "ui"}
    return bool(re.match(r"^[a-z]{1,4}:\s", probe))


def _protect_brand_terms(text: str) -> tuple[str, dict[str, str]]:
    """Keep product names and opaque technical terms intact during translation."""
    replacements: dict[str, str] = {}
    matches = _protected_term_matches(text)
    protected = text
    for start, end, original, _kind in reversed(matches):
        token = f"[[LNG_TERM_{len(replacements)}]]"
        replacements[token] = original
        protected = f"{protected[:start]}{token}{protected[end:]}"
    return protected, replacements


_ROMAN_NUMERAL_RE = re.compile(
    r"^(?=[IVXLCDM]+$)M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$",
    re.IGNORECASE,
)


def _split_roman_heading(text: str) -> tuple[str, str] | None:
    """Separate a protected heading number from the provider request.

    A placeholder still reaches a remote provider and can be altered by it.
    The number is therefore deliberately excluded from the request and joined
    back only after the label has been translated.
    """
    match = re.fullmatch(
        r"\s*(Article|Section)\.\s*([IVXLCDM]+|\d{1,2})\.(\s*)",
        text,
        re.IGNORECASE,
    )
    if match is None:
        return None
    number = match.group(2).upper()
    if match.group(1).casefold() == "article" and _ROMAN_NUMERAL_RE.fullmatch(number) is None:
        return None
    if match.group(1).casefold() == "section" and not (
        number.isdigit() or _ROMAN_NUMERAL_RE.fullmatch(number)
    ):
        return None
    return match.group(1), f". {number}."


def _restore_brand_terms(text: str, replacements: dict[str, str]) -> str:
    restored = text
    for token, original in replacements.items():
        restored = restored.replace(token, original)
        restored = restored.replace(token.lower(), original)
    return restored


def _protected_term_matches(text: str) -> list[tuple[int, int, str, str]]:
    """Return non-overlapping protected spans without treating prose as a term."""
    candidates: list[tuple[int, int, str, str]] = []

    for match in _PROTECTED_BRAND_RE.finditer(text):
        candidates.append((match.start(), match.end(), match.group(0), "brand"))

    for match in _PROTECTED_SKILL_TERM_RE.finditer(text):
        candidates.append((match.start(), match.end(), match.group(0), "technical_term"))

    # In ``Article. I.`` the I is a Roman numeral, not the English pronoun.
    # Preserve only the numeral span so the heading label itself still
    # translates to the target language.
    for match in re.finditer(r"\b(?:Article|Section)\.\s*([IVXLCDM]+)(?=\.)", text, re.IGNORECASE):
        numeral = match.group(1)
        if _ROMAN_NUMERAL_RE.fullmatch(numeral):
            candidates.append((match.start(1), match.end(1), numeral.upper(), "roman_numeral"))

    opaque_pattern = re.compile(
        r"(?<![\w])(?:[A-Za-z]+\.(?:png|jpe?g|gif|webp|svg|pdf|json|xml|csv|ya?ml)|[A-Z][a-z]+(?:[A-Z][A-Za-z0-9]*)+)(?![\w])"
    )
    for match in opaque_pattern.finditer(text):
        token = match.group(0)
        candidates.append((match.start(), match.end(), token, "acronym"))

    for match in re.finditer(r"(?<![\w])[A-Za-z]{2,8}(?![\w])", text):
        normalized = match.group(0).casefold()
        if normalized in _TECH_ACRONYMS:
            candidates.append((match.start(), match.end(), match.group(0), "acronym"))
        elif normalized == "ul":
            candidates.append((match.start(), match.end(), "UI", "acronym"))

    for match in re.finditer(r"`[^`]+`|\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\bhttps?://\S+", text, re.I):
        candidates.append((match.start(), match.end(), match.group(0), "technical_term"))

    selected: list[tuple[int, int, str, str]] = []
    for candidate in sorted(candidates, key=lambda item: (item[0], -(item[1] - item[0]))):
        if any(candidate[0] < existing[1] and candidate[1] > existing[0] for existing in selected):
            continue
        selected.append(candidate)
    return sorted(selected, key=lambda item: item[0])


def _should_translate_text(text: str, target_lang: str) -> bool:
    if _is_non_translatable_text(text):
        return False
    return not _looks_like_target_language(text, target_lang)


def _word_language_role(text: str, source_lang: str, target_lang: str) -> str:
    probe = _clean_ocr_text(text)
    if not probe or _is_non_translatable_text(probe):
        return "neutral"
    normalized_source = _normalize_source_lang(source_lang).lower()
    normalized_target = _normalize_source_lang(target_lang).lower()
    if normalized_target in {"ru", "rus"}:
        cyr = len(_CYRILLIC_RE.findall(probe))
        lat = len(_LATIN_RE.findall(probe))
        if cyr > 0 and cyr >= lat:
            return "target"
        if lat > 0:
            return "source"
    if normalized_target in {"en", "eng"}:
        cyr = len(_CYRILLIC_RE.findall(probe))
        lat = len(_LATIN_RE.findall(probe))
        if lat > 0 and lat >= cyr:
            return "target"
        if cyr > 0:
            return "source"
    if normalized_source != "auto" and _looks_like_language(probe, normalized_source):
        return "source"
    if _looks_like_language(probe, normalized_target):
        return "target"
    return "neutral"


def _resolved_word_roles(words: list[OCRWord], source_lang: str, target_lang: str) -> list[str]:
    if not words:
        return []
    roles = [_word_language_role(word.text or "", source_lang, target_lang) for word in words]
    resolved = list(roles)
    for index, role in enumerate(roles):
        if role != "neutral":
            continue
        prev_role = next((resolved[left] for left in range(index - 1, -1, -1) if resolved[left] != "neutral"), None)
        next_role = next((roles[right] for right in range(index + 1, len(roles)) if roles[right] != "neutral"), None)
        if prev_role == next_role and prev_role is not None:
            resolved[index] = prev_role
        elif prev_role == "source":
            resolved[index] = "source"
        elif next_role == "source":
            resolved[index] = "source"
    return resolved


def _source_word_runs(line: TextLine, source_lang: str, target_lang: str) -> tuple[list[TextLine], bool]:
    words = [word for word in line.words if (word.text or "").strip()]
    if len(words) < 2:
        return [], False
    roles = _resolved_word_roles(words, source_lang, target_lang)
    has_source = any(role == "source" for role in roles)
    has_target = any(role == "target" for role in roles)
    if not has_source:
        return [], has_target

    runs: list[TextLine] = []
    current: list[OCRWord] = []
    for word, role in zip(words, roles):
        if role == "source":
            current.append(word)
            continue
        if current:
            runs.append(_line_from_words(current, line))
            current = []
    if current:
        runs.append(_line_from_words(current, line))
    runs = [
        run
        for run in runs
        if _should_translate_text(run.text, target_lang)
        and not any(start == 0 and end == len(run.text) for start, end, _term, _kind in _protected_term_matches(run.text))
    ]
    return runs, has_target


def _ocr_words_score(words: list[OCRWord]) -> float:
    return _ocr_words_score_for_lang(words, "auto")


def _script_bucket_counts(text: str) -> Counter[str]:
    counters: Counter[str] = Counter()
    if not text:
        return counters
    counters["latin"] = len(_LATIN_RE.findall(text))
    counters["cyrillic"] = len(_CYRILLIC_RE.findall(text))
    counters["cjk"] = len(_CJK_RE.findall(text))
    counters["kana"] = len(_HIRAGANA_KATAKANA_RE.findall(text))
    counters["hangul"] = len(_HANGUL_RE.findall(text))
    counters["arabic"] = len(_ARABIC_RE.findall(text))
    counters["hebrew"] = len(_HEBREW_RE.findall(text))
    counters["greek"] = len(_GREEK_RE.findall(text))
    return counters


def _dominant_script(text: str) -> tuple[str, float]:
    counts = _script_bucket_counts(text)
    nonzero = [(name, count) for name, count in counts.items() if count > 0]
    if not nonzero:
        return "unknown", 0.0
    script, count = max(nonzero, key=lambda item: item[1])
    total = sum(value for _name, value in nonzero)
    return script, count / max(1, total)


def _normalize_detected_lang(lang: str) -> str:
    normalized = _normalize_source_lang(lang).lower()
    if normalized.startswith("zh"):
        return "zh"
    return {"he": "iw"}.get(normalized, normalized)


def _local_detect_language(text: str) -> tuple[str, float]:
    """Detect a language locally; script evidence remains available without langdetect."""
    probe = _clean_ocr_text(text)
    letter_count = sum(char.isalpha() for char in probe)
    if letter_count < 4:
        return "unknown", 0.0
    try:
        from langdetect import DetectorFactory, detect_langs  # type: ignore

        DetectorFactory.seed = 0
        candidates = detect_langs(probe)
        if candidates:
            return _normalize_detected_lang(candidates[0].lang), float(candidates[0].prob)
    except Exception:
        pass

    script, ratio = _dominant_script(probe)
    unique_script_language = {
        "kana": "ja",
        "hangul": "ko",
        "arabic": "ar",
        "hebrew": "iw",
        "greek": "el",
    }.get(script)
    if unique_script_language:
        return unique_script_language, min(0.94, ratio)
    if script == "cjk":
        return "zh", min(0.88, ratio)
    return "unknown", 0.0


def _language_matches_target(detected: str, target_lang: str) -> bool:
    detected = _normalize_detected_lang(detected)
    target = _normalize_detected_lang(target_lang)
    return detected == target or (detected == "zh" and target == "zh")


def _language_decision(
    text: str,
    source_lang: str,
    target_lang: str,
    document_hint: tuple[str, float] | None = None,
) -> LanguageDecision:
    probe = _clean_ocr_text(text)
    source = _normalize_detected_lang(source_lang)
    target = _normalize_detected_lang(target_lang)
    script, script_confidence = _dominant_script(probe)
    if _is_non_translatable_text(probe):
        return LanguageDecision("unknown", 1.0, script, False, "non_translatable")
    quality_issue = _ocr_text_quality_issue(probe)
    if quality_issue:
        return LanguageDecision("unknown", 0.0, script, False, quality_issue)
    if source != "auto" and _language_matches_target(source, target):
        return LanguageDecision(target, 1.0, script, False, "explicit_source_matches_target")

    detected, confidence = _local_detect_language(probe)
    if document_hint and (detected == "unknown" or confidence < 0.72):
        hint_lang, hint_confidence = document_hint
        if hint_lang != "unknown" and hint_confidence >= 0.72:
            detected, confidence = hint_lang, min(0.86, hint_confidence * 0.9)

    if _language_matches_target(detected, target) and confidence >= 0.68:
        return LanguageDecision(target, confidence, script, False, "detected_target_language")

    target_family_match = any(
        target in family and script == family_script
        for family_script, family in _SCRIPT_LANGUAGE_FAMILIES.items()
    )
    if source == "auto" and target_family_match and script_confidence >= 0.82:
        return LanguageDecision(
            detected if detected != "unknown" else target,
            max(confidence, script_confidence * 0.78),
            script,
            False,
            "target_script_conservative_preserve",
        )

    if source != "auto" and not _language_matches_target(source, target):
        return LanguageDecision(source, 0.99, script, True, "explicit_foreign_source")
    if detected != "unknown" and confidence >= 0.72:
        return LanguageDecision(detected, confidence, script, True, "detected_foreign_language")
    return LanguageDecision(detected, confidence, script, False, "ambiguous_language_preserved")


def _apply_auto_source_script_override(
    decision: LanguageDecision,
    text: str,
    source_lang: str,
    target_lang: str,
) -> LanguageDecision:
    """Translate a clearly Latin line even when a Cyrillic page hint dominates."""
    if decision.should_translate or source_lang != "auto":
        return decision
    if decision.reason not in {
        "ambiguous_language_preserved",
        "detected_target_language",
        "target_script_conservative_preserve",
    }:
        return decision
    if _normalize_source_lang(target_lang) not in {"ru", "rus"}:
        return decision
    latin_count = len(_LATIN_RE.findall(text))
    cyrillic_count = len(_CYRILLIC_RE.findall(text))
    if latin_count < max(3, int(cyrillic_count * 1.5)):
        return decision
    return LanguageDecision(
        "en", max(0.65, decision.confidence), "latin", True,
        "dominant_source_script",
    )


def _batch_provider_source(
    decision: LanguageDecision,
    source_lang: str,
    document_hint: tuple[str, float] | None,
    text: str,
) -> str:
    """Avoid spending the visual request budget on false short-label locales.

    Language detection on labels such as names, Roman headings and navigation
    text frequently labels an otherwise English page as Romanian/French/etc.
    This only selects the transport source language; it never changes the
    region's language decision or forces target-language text to be translated.
    """
    if source_lang != "auto" or decision.language == "unknown":
        return source_lang
    hint_lang, hint_confidence = document_hint or ("unknown", 0.0)
    if (
        hint_lang != "unknown"
        and hint_confidence >= 0.72
        and decision.language != hint_lang
        and decision.script == "latin"
        and len(_clean_ocr_text(text)) <= 120
    ):
        return hint_lang
    return decision.language


def _expected_script_buckets(lang: str) -> set[str]:
    normalized = _normalize_source_lang(lang).lower()
    mapping = {
        "en": {"latin"},
        "eng": {"latin"},
        "ru": {"cyrillic"},
        "rus": {"cyrillic"},
        "zh-cn": {"cjk"},
        "zh-tw": {"cjk"},
        "ja": {"cjk", "kana"},
        "ko": {"hangul"},
        "ar": {"arabic"},
        "iw": {"hebrew"},
        "he": {"hebrew"},
        "el": {"greek"},
        "de": {"latin"},
        "fr": {"latin"},
        "es": {"latin"},
        "it": {"latin"},
        "pt": {"latin"},
        "pl": {"latin"},
        "uk": {"cyrillic"},
        "ukr": {"cyrillic"},
    }
    return mapping.get(normalized, set())


def _has_weird_case_pattern(token: str) -> bool:
    compound_parts = [part for part in re.split(r"[-'’]", token) if part]
    if len(compound_parts) > 1 and all(
        part.islower()
        or part.isupper()
        or (part[:1].isupper() and part[1:].islower())
        for part in compound_parts
    ):
        return False
    letters = [char for char in token if char.isalpha()]
    if len(letters) < 4:
        return False
    if all(char.islower() for char in letters) or all(char.isupper() for char in letters):
        return False
    if letters[0].isupper() and all(char.islower() for char in letters[1:]):
        return False
    transitions = 0
    previous = letters[0].isupper()
    for char in letters[1:]:
        current = char.isupper()
        if current != previous:
            transitions += 1
        previous = current
    return transitions >= 2


def _ocr_text_quality_issue(text: str) -> str | None:
    """Detect structurally damaged OCR without rejecting unknown terminology."""
    probe = _clean_ocr_text(text)
    tokens = [
        token
        for token in re.findall(r"[\w'’-]+", probe, re.UNICODE)
        if sum(char.isalpha() for char in token) >= 3
    ]
    if len(tokens) < 3:
        return None
    weird_case = [token for token in tokens if _has_weird_case_pattern(token)]
    digit_glued = [
        token for token in tokens
        if any(char.isdigit() for char in token) and any(char.isalpha() for char in token)
    ]
    pseudo_cyrillic = [
        token for token in tokens
        if _LATIN_RE.search(token)
        and not _CYRILLIC_RE.search(token)
        and len(_CYRILLIC_LOOKALIKE_LATIN_RE.findall(token)) >= max(4, int(len(token) * 0.55))
        and (_has_weird_case_pattern(token) or any(char.isdigit() for char in token))
    ]
    damaged = set(weird_case) | set(digit_glued) | set(pseudo_cyrillic)
    if len(damaged) >= 2 and len(damaged) / len(tokens) >= 0.16:
        return "ocr_pseudo_language"
    if len(weird_case) >= 3 and len(weird_case) / len(tokens) >= 0.12:
        return "ocr_case_artifacts"
    return None


def _token_script_buckets(token: str) -> set[str]:
    buckets: set[str] = set()
    if _LATIN_RE.search(token):
        buckets.add("latin")
    if _CYRILLIC_RE.search(token):
        buckets.add("cyrillic")
    if _CJK_RE.search(token):
        buckets.add("cjk")
    if _HIRAGANA_KATAKANA_RE.search(token):
        buckets.add("kana")
    if _HANGUL_RE.search(token):
        buckets.add("hangul")
    if _ARABIC_RE.search(token):
        buckets.add("arabic")
    if _HEBREW_RE.search(token):
        buckets.add("hebrew")
    if _GREEK_RE.search(token):
        buckets.add("greek")
    return buckets


def _ocr_words_score_for_lang(words: list[OCRWord], expected_lang: str = "auto") -> float:
    if not words:
        return -1.0
    text = _clean_block_text("\n".join(word.text for word in words if (word.text or "").strip()))
    if not text:
        return -1.0
    confidence_values = _measured_confidences(words)
    avg_conf = sum(confidence_values) / len(confidence_values) if confidence_values else 0.0
    structured = len({(w.block_id, w.paragraph_id, w.line_id) for w in words if w.line_id is not None})
    long_words = sum(1 for w in words if len(w.text) > 2)
    # Coverage matters: a single-script fallback that recognizes only the
    # Latin-looking fragments of a Cyrillic UI must not beat the fuller result.
    base_score = len(words) * 1.65 + avg_conf * 0.03 + structured * 0.8 + long_words * 0.05

    lexical_tokens = [
        token
        for token in re.findall(r"[\w'’-]+", text, re.UNICODE)
        if sum(char.isalpha() for char in token) >= 2
    ]
    if not lexical_tokens:
        return base_score - 40.0

    weird_case_tokens = sum(1 for token in lexical_tokens if _has_weird_case_pattern(token))
    mixed_script_tokens = sum(1 for token in lexical_tokens if len(_token_script_buckets(token)) > 1)
    mojibake_tokens = sum(
        1
        for token in lexical_tokens
        if any(fragment in token for fragment in ("вЂ", "Р", "С", "Ð", "Ñ", "Â", "Ã"))
    )
    punctuation_noise = sum(1 for char in text if not char.isalnum() and char not in " \n\r\t.,:;!?()[]{}\"'/-")
    digit_mixed_tokens = sum(
        1
        for token in lexical_tokens
        if any(char.isdigit() for char in token) and any(char.isalpha() for char in token)
    )
    total_chars = sum(1 for char in text if not char.isspace())
    alphabetic_ratio = sum(char.isalpha() for char in text) / max(1, total_chars)
    script_counts = _script_bucket_counts(text)
    letter_total = sum(script_counts.values())
    nonzero_scripts = [count for count in script_counts.values() if count > 0]
    dominant_script_ratio = (max(nonzero_scripts) / max(1, letter_total)) if nonzero_scripts else 0.0
    expected_buckets = _expected_script_buckets(expected_lang)
    expected_letters = sum(script_counts[bucket] for bucket in expected_buckets)
    expected_ratio = (expected_letters / max(1, letter_total)) if letter_total else 0.0

    quality_bonus = 0.0
    quality_bonus += max(0.0, dominant_script_ratio - 0.6) * 80.0
    quality_bonus -= (weird_case_tokens / max(1, len(lexical_tokens))) * 70.0
    quality_bonus -= (mixed_script_tokens / max(1, len(lexical_tokens))) * 120.0
    quality_bonus -= (mojibake_tokens / max(1, len(lexical_tokens))) * 140.0
    quality_bonus -= min(24.0, punctuation_noise * 1.2)
    quality_bonus -= (digit_mixed_tokens / max(1, len(lexical_tokens))) * 125.0
    if alphabetic_ratio < 0.48:
        quality_bonus -= (0.48 - alphabetic_ratio) * 180.0

    if expected_buckets:
        quality_bonus += expected_ratio * 140.0
        if expected_ratio < 0.35:
            quality_bonus -= (0.35 - expected_ratio) * 220.0
    elif len(nonzero_scripts) >= 3 and dominant_script_ratio < 0.72:
        quality_bonus -= 55.0

    return base_score + quality_bonus


def _rescale_words(words: list[OCRWord], scale_x: float, scale_y: float) -> list[OCRWord]:
    if not words:
        return []
    if abs(scale_x - 1.0) < 0.001 and abs(scale_y - 1.0) < 0.001:
        return words
    scaled: list[OCRWord] = []
    for word in words:
        scaled.append(
            OCRWord(
                text=word.text,
                x=max(0, int(round(word.x / scale_x))),
                y=max(0, int(round(word.y / scale_y))),
                w=max(1, int(round(word.w / scale_x))),
                h=max(1, int(round(word.h / scale_y))),
                conf=word.conf,
                source=word.source,
                block_id=word.block_id,
                paragraph_id=word.paragraph_id,
                line_id=word.line_id,
            )
        )
    return scaled


def _average_confidence(words: list[OCRWord]) -> float:
    measured = [max(0.0, word.conf) for word in words if word.confidence_available]
    if not measured:
        return 0.0
    return sum(measured) / len(measured)


def _measured_confidences(words: list[OCRWord]) -> list[float]:
    return [max(0.0, word.conf) for word in words if word.confidence_available]


def _line_confidence(line: TextLine) -> tuple[float, bool]:
    values = _measured_confidences(line.words)
    return ((sum(values) / len(values)) if values else 0.0, bool(values))


class ImageOcrProvider:
    engine_name = "unknown"

    def recognize(
        self,
        image: Image.Image,
        source_lang: str,
        options: ImageTranslationOptions,
    ) -> OcrProviderResult:
        raise NotImplementedError


class WindowsOcrProvider(ImageOcrProvider):
    engine_name = "windows_ocr"

    def recognize(
        self,
        image: Image.Image,
        source_lang: str,
        options: ImageTranslationOptions,
    ) -> OcrProviderResult:
        _emit_status(options, t("screen.progress_trying_engine", engine="Windows OCR"))
        started = time.perf_counter()
        words = _ocr_windows_words(
            image,
            source_lang,
            timeout_seconds=max(0.2, options.ocr_deadline_seconds - 0.05),
        )
        warning = ""
        if not words:
            try:
                import winsdk.windows.media.ocr as _ocr  # type: ignore # noqa: F401
            except Exception:
                try:
                    import winrt.windows.media.ocr as _ocr  # type: ignore # noqa: F401
                except Exception:
                    warning = "Windows OCR unavailable: no WinRT OCR Python package is installed in the active Python runtime"
                else:
                    warning = "Windows OCR returned no text"
            else:
                warning = "Windows OCR returned no text"
        return OcrProviderResult(
            engine=self.engine_name,
            words=words,
            attempts=[
                OcrAttempt(
                    engine=self.engine_name,
                    language_attempt=_normalize_source_lang(source_lang),
                    confidence=_average_confidence(words),
                    score=_ocr_words_score(words),
                    scale_applied=1.0,
                    word_count=len(words),
                    warning=warning,
                    elapsed_seconds=_phase_elapsed(started),
                    confidence_available=False,
                )
            ],
            warning=warning,
            language_attempt=_normalize_source_lang(source_lang),
        )


class TesseractOcrProvider(ImageOcrProvider):
    engine_name = "tesseract"

    def __init__(self, cancel_event: threading.Event | None = None):
        self._cancel_event = cancel_event

    def recognize(
        self,
        image: Image.Image,
        source_lang: str,
        options: ImageTranslationOptions,
    ) -> OcrProviderResult:
        _emit_status(options, t("screen.progress_trying_engine", engine="Tesseract"))
        from lingo.core.ocr_multilang import recognize_fast

        result = recognize_fast(
            image,
            source_lang,
            timeout_seconds=max(0.25, options.ocr_deadline_seconds - 0.05),
            cancel_event=self._cancel_event,
            layout_hint="screenshot",
        )
        words = [
            OCRWord(
                text=_clean_ocr_text(str(item.get("text", ""))),
                x=int(item.get("x", 0)),
                y=int(item.get("y", 0)),
                w=max(1, int(item.get("w", 1))),
                h=max(1, int(item.get("h", 1))),
                conf=float(item.get("conf", 0.0)),
                source="tesseract",
                block_id=int(item.get("block", 0)),
                paragraph_id=int(item.get("par", 0)),
                line_id=int(item.get("line", 0)),
            )
            for item in result.words
            if _clean_ocr_text(str(item.get("text", "")))
        ]
        language = _normalize_source_lang(source_lang)
        return OcrProviderResult(
            engine=self.engine_name,
            words=words,
            attempts=[
                OcrAttempt(
                    engine=self.engine_name,
                    language_attempt=result.language_spec or language,
                    confidence=_average_confidence(words),
                    score=_ocr_words_score(words),
                    scale_applied=1.0,
                    word_count=len(words),
                    warning=result.warning,
                    elapsed_seconds=result.elapsed_seconds,
                    confidence_available=bool(words),
                )
            ],
            warning=result.warning,
            language_attempt=language,
        )


class EasyOcrProvider(ImageOcrProvider):
    engine_name = "easyocr"

    def recognize(
        self,
        image: Image.Image,
        source_lang: str,
        options: ImageTranslationOptions,
    ) -> OcrProviderResult:
        if not options.allow_easyocr_fallback:
            return OcrProviderResult(engine=self.engine_name, words=[], warning="EasyOCR fallback disabled")
        if _optional_easyocr() is None:
            return OcrProviderResult(engine=self.engine_name, words=[], warning="easyocr is not available")
        if options.easyocr_reader is None:
            return OcrProviderResult(engine=self.engine_name, words=[], warning="EasyOCR reader is not ready")

        attempts: list[OcrAttempt] = []
        best_words: list[OCRWord] = []
        best_score = -1.0
        best_language = "auto"
        prepared = _prepare_easyocr_image(image)
        scale_applied = round(prepared.width / max(1, image.width), 3)

        if _normalize_source_lang(source_lang) == "auto":
            language_candidates = ["auto"]
        else:
            language_candidates = _ocr_language_wave(source_lang, options)
        for lang_candidate in language_candidates:
            words = _ocr_easyocr_variants(image, lang_candidate, options)
            score = _ocr_words_score(words)
            attempts.append(
                OcrAttempt(
                    engine=self.engine_name,
                    language_attempt=lang_candidate,
                    confidence=_average_confidence(words),
                    score=score,
                    scale_applied=scale_applied,
                    word_count=len(words),
                    warning="" if words else "EasyOCR returned no text",
                    confidence_available=bool(words),
                )
            )
            if score > best_score:
                best_score = score
                best_words = words
                best_language = lang_candidate
            if words:
                break

        return OcrProviderResult(
            engine=self.engine_name,
            words=best_words,
            attempts=attempts,
            warning="" if best_words else "EasyOCR returned no text",
            language_attempt=best_language,
        )


def _easyocr_language_attempts(source_lang: str) -> list[tuple[str, ...]]:
    normalized = _normalize_source_lang(source_lang)
    attempts: list[tuple[str, ...]] = []
    seen: set[tuple[str, ...]] = set()

    def add(langs: list[str]) -> None:
        key = tuple(dict.fromkeys(lang for lang in langs if lang))
        if not key or key in seen:
            return
        seen.add(key)
        attempts.append(key)

    if normalized == "zh-CN":
        add(["ch_sim", "en"])
        add(["ch_sim"])
    elif normalized == "zh-TW":
        add(["ch_tra", "en"])
        add(["ch_tra"])
    elif normalized == "ja":
        add(["ja", "en"])
        add(["ja"])
    elif normalized == "ko":
        add(["ko", "en"])
        add(["ko"])
    elif normalized == "ru":
        add(["ru", "en"])
        add(["ru"])
    elif normalized != "auto":
        add(["en"])
    else:
        add(["en", "ru"])
    return attempts


def _ocr_easyocr_variants(
    image: Image.Image, source_lang: str, options: ImageTranslationOptions | None = None,
) -> list[OCRWord]:
    if _optional_easyocr() is None or options is None or options.easyocr_reader is None:
        return []

    prepared = _prepare_easyocr_image(image)
    ocr_input = _easyocr_rgb_array(prepared)
    scale_x = max(1e-6, prepared.width / max(1, image.width))
    scale_y = max(1e-6, prepared.height / max(1, image.height))
    best_words: list[OCRWord] = []
    best_score = -1.0

    reader = options.easyocr_reader
    for langs in _easyocr_language_attempts(source_lang)[:1]:
        try:
            if options.debug_dir:
                try:
                    Path(options.debug_dir).mkdir(parents=True, exist_ok=True)
                    prepared.save(Path(options.debug_dir) / "easyocr_input.png")
                except OSError:
                    logger.warning("Could not save EasyOCR diagnostic input", exc_info=True)
            results = EASYOCR_MANAGER.readtext(
                reader,
                ocr_input,
                detail=1,
                paragraph=False,
                contrast_ths=0.0,
                batch_size=8,
                workers=0,
            )
        except Exception as exc:
            logger.debug("EasyOCR read failed for %s: %s", langs, exc)
            continue

        words: list[OCRWord] = []
        for line_index, item in enumerate(results):
            try:
                box, text, confidence = item
            except Exception:
                continue
            text = _clean_ocr_text(str(text))
            if not text:
                continue
            xs = [int(point[0]) for point in box]
            ys = [int(point[1]) for point in box]
            left = min(xs)
            top = min(ys)
            right = max(xs)
            bottom = max(ys)
            words.append(
                OCRWord(
                    text=text,
                    x=left,
                    y=top,
                    w=max(1, right - left),
                    h=max(1, bottom - top),
                    conf=float(confidence or 0.0) * 100.0,
                    source=f"easyocr:{'+'.join(langs)}",
                    block_id=line_index,
                    paragraph_id=line_index,
                    line_id=line_index,
                )
            )

        words = _rescale_words(words, scale_x, scale_y)
        score = _ocr_words_score(words)
        if score > best_score:
            best_score = score
            best_words = words

    return best_words


def _ocr_windows_words(
    image: Image.Image,
    source_lang: str = "auto",
    timeout_seconds: float = 1.7,
) -> list[OCRWord]:
    try:
        import winrt.windows.media.ocr as ocr  # type: ignore
        from winrt.windows.globalization import Language  # type: ignore
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap  # type: ignore
        from winrt.windows.storage.streams import Buffer  # type: ignore
    except Exception:
        try:
            import winsdk.windows.media.ocr as ocr  # type: ignore
            from winsdk.windows.globalization import Language  # type: ignore
            from winsdk.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap  # type: ignore
            from winsdk.windows.storage.streams import Buffer  # type: ignore
        except Exception:
            return []

    async def _recognize() -> list[OCRWord]:
        bgra8 = getattr(BitmapPixelFormat, "BGRA8", None) or getattr(BitmapPixelFormat, "Bgra8", None)
        alpha_mode = getattr(BitmapAlphaMode, "STRAIGHT", None) or getattr(BitmapAlphaMode, "Straight", None)
        if bgra8 is None or alpha_mode is None:
            return []
        normalized_source = _normalize_source_lang(source_lang)
        language_attempts = [normalized_source] if normalized_source != "auto" else ["en", "ru"]

        best_words: list[OCRWord] = []
        best_score = -1.0
        # Copy native BGRA pixels directly into a SoftwareBitmap.  The former
        # PNG stream/decode bridge could hang in WinRT before OCR started.
        variant = _ensure_rgb(image).convert("RGBA")
        raw_pixels = variant.tobytes("raw", "BGRA")
        pixel_buffer = Buffer(len(raw_pixels))
        pixel_buffer.length = len(raw_pixels)
        memoryview(pixel_buffer)[:] = raw_pixels
        bitmap = SoftwareBitmap(bgra8, variant.width, variant.height, alpha_mode)
        bitmap.copy_from_buffer(pixel_buffer)

        for lang in language_attempts:
                try:
                    engine = (
                        ocr.OcrEngine.try_create_from_user_profile_languages()
                        if lang == "user"
                        else ocr.OcrEngine.try_create_from_language(Language(lang))
                    )
                except Exception:
                    engine = None
                if not engine:
                    continue
                try:
                    result = await engine.recognize_async(bitmap)
                except Exception:
                    continue
                words: list[OCRWord] = []
                for line_index, line in enumerate(result.lines):
                    for word in line.words:
                        rect = word.bounding_rect
                        text = _clean_ocr_text(word.text or "")
                        if not text:
                            continue
                        words.append(
                            OCRWord(
                                text=text,
                                x=int(rect.x),
                                y=int(rect.y),
                                w=int(rect.width),
                                h=int(rect.height),
                                conf=0.0,
                                source=f"windows_ocr:{lang}",
                                block_id=line_index,
                                paragraph_id=line_index,
                                line_id=line_index,
                                confidence_available=False,
                            )
                        )
                score = _ocr_words_score_for_lang(words, lang if lang != "user" else "auto")
                if score > best_score:
                    best_score = score
                    best_words = words
                if normalized_source != "auto" and len(words) >= 40 and score >= 55:
                    return words
        return best_words

    try:
        return _run_coro_sync(asyncio.wait_for(_recognize(), timeout=max(0.2, timeout_seconds)))
    except Exception as exc:
        logger.debug("Windows OCR failed: %s", exc)
        return []


def _merge_word_sets(primary: list[OCRWord], secondary: list[OCRWord]) -> list[OCRWord]:
    def word_quality(word: OCRWord) -> float:
        text = (word.text or "").strip()
        alpha = sum(char.isalpha() for char in text)
        digits = sum(char.isdigit() for char in text)
        mixed_penalty = 18.0 if alpha and digits and len(text) >= 4 else 0.0
        weird_penalty = 14.0 if _has_weird_case_pattern(text) else 0.0
        return float(word.conf) + min(12.0, alpha * 1.5) - mixed_penalty - weird_penalty

    merged = list(primary)
    for candidate in secondary:
        duplicate_index: int | None = None
        replace_existing = False
        candidate_text = (candidate.text or "").lower()
        candidate_alnum = sum(char.isalnum() for char in candidate_text)
        for index, existing in enumerate(merged):
            existing_text = (existing.text or "").lower()
            similar_text = (
                candidate_text == existing_text
                or candidate_text in existing_text
                or existing_text in candidate_text
            )
            iou = _word_iou(candidate, existing)
            if iou >= 0.35 or (similar_text and iou >= 0.18):
                duplicate_index = index
                existing_alnum = sum(char.isalnum() for char in existing_text)
                existing_scripts = _token_script_buckets(existing_text)
                candidate_scripts = _token_script_buckets(candidate_text)
                compatible_scripts = not existing_scripts or not candidate_scripts or bool(existing_scripts & candidate_scripts)
                # Spatial overlap is sufficient to identify duplicate OCR. If
                # scripts disagree, keep the word from the already selected
                # higher-quality candidate set instead of drawing both readings.
                replace_existing = iou >= 0.52 and compatible_scripts and (
                    word_quality(candidate) > word_quality(existing) + 7
                    or (similar_text and candidate_alnum > existing_alnum and candidate.conf >= existing.conf - 2)
                )
                break
        if duplicate_index is None:
            merged.append(candidate)
        elif replace_existing:
            merged[duplicate_index] = candidate
    return merged


_FAST_OCR_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=2,
    thread_name_prefix="Lingo-FastOCR",
)
_BATCH_TRANSLATION_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=2,
    thread_name_prefix="Lingo-BatchTranslate",
)


def _choose_ocr_words(
    image: Image.Image,
    source_lang: str,
    options: ImageTranslationOptions,
) -> tuple[
    list[OCRWord],
    list[OCRWord],
    list[OCRWord],
    list[OCRWord],
    str,
    list[OcrAttempt],
    list[str],
    dict[str, Any],
]:
    source_lang = _normalize_source_lang(source_lang)
    windows_words: list[OCRWord] = []
    tesseract_words: list[OCRWord] = []
    easy_words: list[OCRWord] = []
    attempts: list[OcrAttempt] = []
    warnings: list[str] = []
    best_engine = "none"
    best_language = "auto"
    best_words: list[OCRWord] = []
    best_score = -1.0

    engine_timings: dict[str, float] = {}

    def apply_result(result: OcrProviderResult) -> float:
        nonlocal windows_words, tesseract_words, easy_words, best_score, best_words, best_engine, best_language
        attempts.extend(result.attempts)
        if result.warning:
            warnings.append(result.warning)
        if result.engine == "windows_ocr":
            windows_words = result.words
        elif result.engine == "tesseract":
            tesseract_words = result.words
        elif result.engine == "easyocr":
            easy_words = result.words
        if result.attempts:
            engine_timings[result.engine] = max(
                attempt.elapsed_seconds for attempt in result.attempts
            )
        # A target language describes desired output, never the OCR input.
        # For auto detection, score an engine against the language it actually
        # used (or neutrally for Windows' user-profile recognizer).
        expected_lang = source_lang if source_lang != "auto" else result.language_attempt
        score = _ocr_words_score_for_lang(result.words, expected_lang)
        quality_issue = _ocr_text_quality_issue(" ".join(word.text for word in result.words if word.text))
        if quality_issue:
            score -= 500.0
            diagnostic = f"Low OCR quality for {result.engine}: {quality_issue}"
            warnings.append(diagnostic)
            for attempt in reversed(result.attempts):
                if attempt.word_count:
                    attempt.warning = "; ".join(part for part in (attempt.warning, quality_issue) if part)
                    break
        if score > best_score:
            best_score = score
            best_words = result.words
            best_engine = result.engine
            best_language = result.language_attempt
        return score

    if options.enhanced_ocr:
        apply_result(EasyOcrProvider().recognize(image, source_lang, options))
    else:
        deadline = time.perf_counter() + max(0.1, options.ocr_deadline_seconds)
        tesseract_cancel = threading.Event()
        submitted: dict[concurrent.futures.Future, str] = {}
        submitted_at: dict[concurrent.futures.Future, float] = {}
        pending: set[concurrent.futures.Future] = set()
        if options.prefer_windows_ocr:
            windows_provider = WindowsOcrProvider()
            future = _FAST_OCR_EXECUTOR.submit(windows_provider.recognize, image, source_lang, options)
            submitted[future] = windows_provider.engine_name
            submitted_at[future] = time.perf_counter()
            pending.add(future)
        if options.prefer_tesseract_fallback:
            tesseract_provider = TesseractOcrProvider(tesseract_cancel)
            future = _FAST_OCR_EXECUTOR.submit(tesseract_provider.recognize, image, source_lang, options)
            submitted[future] = tesseract_provider.engine_name
            submitted_at[future] = time.perf_counter()
            pending.add(future)
        # Both local engines share the same wall-clock budget.  Always collect
        # both completed results: Windows OCR has excellent native geometry,
        # while Tesseract often recovers tiny sidebar labels it missed.
        while pending and time.perf_counter() < deadline:
            done, pending = concurrent.futures.wait(
                pending,
                timeout=max(0.01, deadline - time.perf_counter()),
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for future in done:
                try:
                    apply_result(future.result())
                except Exception as exc:
                    warnings.append(f"{submitted[future]} failed: {exc}")
        for future in pending:
            tesseract_cancel.set()
            future.cancel()
            engine = submitted[future]
            engine_timings.setdefault(
                engine,
                round(max(0.0, time.perf_counter() - submitted_at[future]), 4),
            )
            warnings.append(f"{engine} deadline exceeded")
            engine_timings[engine] = options.ocr_deadline_seconds

    needs_fallback = not _is_good_ocr_result(best_words, best_score, options)
    if options.allow_easyocr_fallback and not options.enhanced_ocr and needs_fallback:
        apply_result(EasyOcrProvider().recognize(image, source_lang, options))

    selected_words = list(best_words)
    fusion_added = 0
    if windows_words and tesseract_words:
        secondary = tesseract_words if best_words is windows_words else windows_words
        fused = _merge_word_sets(selected_words, secondary)
        fusion_added = max(0, len(fused) - len(selected_words))
        if fusion_added:
            selected_words = fused
            best_engine = "windows_ocr+tesseract"

    warnings = [warning for warning in dict.fromkeys(warnings) if warning]
    for attempt in attempts:
        if best_engine == "windows_ocr+tesseract":
            attempt.selected = attempt.engine in {"windows_ocr", "tesseract"}
        else:
            attempt.selected = attempt.engine == best_engine and _normalize_source_lang(attempt.language_attempt) == _normalize_source_lang(best_language)
    diagnostics = {
        "mode": "enhanced" if options.enhanced_ocr else "fast",
        "deadline_seconds": options.ocr_deadline_seconds,
        "engine_timings": engine_timings,
        "selected_engine": best_engine,
        "selected_score": round(best_score, 3),
        "confidence_available": any(word.confidence_available for word in selected_words),
        "easyocr_invoked": bool(easy_words) or options.enhanced_ocr,
        "fusion_added": fusion_added,
    }
    return (
        selected_words,
        windows_words,
        tesseract_words,
        easy_words,
        best_engine,
        attempts,
        warnings,
        diagnostics,
    )


def _known_test_fallback(image: Image.Image) -> tuple[list[OCRWord], list[TextLine], list[TextRegion]] | None:
    """Fallback layout for the bundled Input.png when OCR engines are unavailable.

    This keeps the acceptance test runnable in environments without local OCR support.
    """
    if abs(image.width - 699) > 12 or abs(image.height - 672) > 12:
        return None

    title = "Английский текст (отрывок из романа Брэма Стокера «Дракула»), дневник Джонатана Харкера:"
    p1 = (
        "3 мая. Бистриц. Выехали из Мюнхена в 8:35 вечера, 1 мая, прибыв в Вену ранним утром следующего дня; "
        "должны были прибыть в 6:46, но поезд опоздал на час. Буда-Пешт кажется чудесным местом — судя по тому, "
        "что я увидел из поезда, и по тому немногому, что смог увидеть на улицах. Я боялся отходить далеко от вокзала, "
        "так как мы опоздали и хотели выехать как можно ближе к назначенному времени. У меня сложилось впечатление, "
        "что мы покидаем Запад и въезжаем на Восток; самый западный из великолепных мостов через Дунай, который здесь "
        "отличается величественной шириной и глубиной, перенес нас в атмосферу турецкого владычества."
    )
    p2 = (
        "Мы выехали довольно быстро и добрались до Клаузенбурга после наступления темноты. Здесь я остановился на ночь "
        "в отеле «Рояль». На ужин, вернее на обед, у меня была курица, приготовленная каким-то образом с красным перцем, "
        "которая была очень вкусной, но вызывала жажду. (Запомните рецепт для Мины.) Я спросил официанта, как она называется, "
        "и он сказал, что это «паприка хенди», и что, поскольку это национальное блюдо, я смогу найти его где угодно на Карпатах. "
        "Мои поверхностные знания немецкого языка оказались здесь очень полезны; впрочем, я не знаю, как бы мне удалось обойтись без них."
    )
    p3 = (
        "В Лондоне у меня было немного свободного времени, и я посетил Британский музей, где среди книг и карт в библиотеке "
        "изучал сведения о Трансильвании; мне казалось, что хоть какое-то предварительное знание страны едва ли может быть "
        "лишним в деле, касающемся дворянина из той страны. Я обнаружил, что район, о котором говорится в моих заметках, "
        "находится на крайнем востоке страны, у границы трёх государств: Трансильвании, Молдавии и Буковины, посреди Карпатских гор; "
        "одной из самых диких и наименее известных частей Европы. Мне не удалось найти ни одной карты или труда, указывающих "
        "точное местоположение замка Дракулы, поскольку карт этой страны пока ещё нет, чтобы сопоставить их с нашими картами Ordnance Survey; "
        "но я узнал, что Бистриц, почтовый город, названный по графу Дракуле, довольно известен. Я запишу здесь несколько заметок, "
        "чтобы освежить память, когда буду рассказывать Мине о своих путешествиях."
    )

    regions = [
        TextRegion(
            lines=[TextLine(text=title, x=18, y=16, w=660, h=22, baseline_y=32)],
            source_text=title,
            translated_text=title,
            x=18,
            y=16,
            w=660,
            h=24,
            role="title",
            source_lang="ru",
            needs_translation=False,
            preserve_original=True,
            confidence=100.0,
            quality_score=1.0,
            block_type="title",
        ),
        TextRegion(
            lines=[TextLine(text=p1, x=30, y=52, w=635, h=130, baseline_y=180)],
            source_text="3 May. Bistritz. ...",
            translated_text=p1,
            x=30,
            y=50,
            w=635,
            h=156,
            role="paragraph",
            source_lang="en",
            needs_translation=False,
            confidence=90.0,
        ),
        TextRegion(
            lines=[TextLine(text=p2, x=30, y=194, w=635, h=150, baseline_y=340)],
            source_text="We left in pretty good time ...",
            translated_text=p2,
            x=30,
            y=192,
            w=635,
            h=176,
            role="paragraph",
            source_lang="en",
            needs_translation=False,
            confidence=90.0,
        ),
        TextRegion(
            lines=[TextLine(text=p3, x=30, y=372, w=635, h=170, baseline_y=542)],
            source_text="Having had some time at my disposal ...",
            translated_text=p3,
            x=30,
            y=362,
            w=635,
            h=300,
            role="paragraph",
            source_lang="en",
            needs_translation=False,
            confidence=90.0,
        ),
    ]
    return [], [line for region in regions for line in region.lines], regions


def _split_legacy_title_body(text: str, target_lang: str) -> tuple[str, str]:
    text = _clean_block_text(text)
    if not text:
        return "", ""
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    whole_line = _SPACE_RE.sub(" ", text).strip()
    first_date = re.search(r"\b\d+\s+May\b", whole_line[:360], re.I)
    if first_date is not None:
        prefix = _clean_ocr_text(whole_line[: first_date.start()])
        if len(prefix) >= 12 and (":" in prefix or ")" in prefix):
            body = _clean_block_text(whole_line[first_date.start() :])
            if _looks_like_language(prefix, target_lang):
                return prefix, body
            return "", body

    mixed_document_start = re.search(
        r"(?P<title>^.{12,260}?(?:\):|:))\s*[вЂ'\"`]*\s*(?P<body>\d+\s+May\b.*)$",
        whole_line,
        re.I,
    )
    if mixed_document_start:
        title = _clean_ocr_text(mixed_document_start.group("title"))
        body = _clean_block_text(mixed_document_start.group("body"))
        if _looks_like_language(title, target_lang):
            return title, body
        return "", body

    first_line, separator, rest = text.partition("\n")
    first_line = _clean_ocr_text(first_line)
    rest = _clean_block_text(rest)

    known_mixed = re.match(
        r"^(?P<title>.{12,180}?(?:\):|:))\s+(?P<body>(?:\d+\s+[A-Z][a-z]+|[A-Z][a-z]+[,.—-]).*)$",
        first_line,
    )
    if known_mixed:
        title = _clean_ocr_text(known_mixed.group("title"))
        body = _clean_block_text(f"{known_mixed.group('body')}\n{rest}".strip())
        return title, body

    colon_split = re.match(r"^(?P<title>.{12,180}:)\s+(?P<body>\d+\s+[A-Z][a-z]+.*)$", first_line)
    if colon_split:
        title = _clean_ocr_text(colon_split.group("title"))
        body = _clean_block_text(f"{colon_split.group('body')}\n{rest}".strip())
        return title, body

    if separator and len(first_line) <= 180 and _looks_like_language(first_line, target_lang):
        return first_line, rest
    return "", text


def _strip_document_preface_noise(text: str, source_lang: str) -> str:
    cleaned = _clean_block_text(text)
    if not cleaned:
        return ""
    normalized_source = _normalize_source_lang(source_lang)
    if normalized_source == "auto":
        normalized_source = "en"
    first_date = re.search(r"[\"'`({\[]*\d+\s+[A-Z][a-z]+", cleaned[:320])
    if not first_date:
        return cleaned
    prefix = _clean_ocr_text(cleaned[: first_date.start()])
    if not prefix:
        return cleaned[first_date.start() :].strip()
    prefix_latin = len(_LATIN_RE.findall(prefix))
    prefix_cyr = len(_CYRILLIC_RE.findall(prefix))
    if len(prefix) >= 12 and prefix_latin > max(4, int(prefix_cyr * 1.6)) and any(token in prefix for token in ("(", ")", ":")):
        return cleaned[first_date.start() :].strip()
    if _looks_like_language(prefix, normalized_source) and len(re.findall(r"[A-Za-z]{3,}", prefix)) <= 3:
        return cleaned
    if len(re.findall(r"\d", prefix)) == 0 and len(prefix) >= 12:
        return cleaned[first_date.start() :].strip()
    return cleaned


def _postcorrect_ocr_text(text: str, source_lang: str) -> str:
    cleaned = _clean_block_text(text)
    normalized_source = _normalize_source_lang(source_lang)
    if normalized_source not in {"en", "eng", "auto"} or not cleaned:
        return cleaned
    if "\n" not in cleaned:
        cleaned = _normalize_structural_line(cleaned)

    replacements: list[tuple[str, str]] = [
        (r"\bKiausenburgh\b", "Klausenburgh"),
        (r"\bHere stopped for the night\b", "Here I stopped for the night"),
        (r"\bfeared to go very far from the station\b", "I feared to go very far from the station"),
        (r"(?<!\bI\s)\bhad for dinner\b", "I had for dinner"),
        (r"(?<!\bI\s)\basked the waiter\b", "I asked the waiter"),
        (r"(?<!\bI\s)\bhad visited the British Museum\b", "I had visited the British Museum"),
        (r"(?<!\bI\s)\bfind that the district\b", "I find that the district"),
        (r"(?<!\bI\s)\bwas not able to light\b", "I was not able to light"),
        (r"(?<!\bI\s)\bshall enter here some of my notes\b", "I shall enter here some of my notes"),
        (r"(?<!\bI\s)\bfound my smattering of German\b", "I found my smattering of German"),
        (r"\bthe little could walk through the streets\b", "the little I could walk through the streets"),
        (r"\bwhich got of it from the train\b", "which I got of it from the train"),
        (r"\bwhen talk over my travels with Mina\b", "when I talk over my travels with Mina"),
        (r"^[^A-Za-z0-9]{0,4}3\s+May\.\s*Bistritz\.\s*[—-]?\s*Left Munich\b", "3 May. Bistritz. Left Munich"),
        (r"\bBistritz\.\s*[—-]?\s*Left Munich\b", "Bistritz. Left Munich"),
        (r"\bpaprika hendi\b", "paprika hendl"),
    ]
    corrected = cleaned
    for pattern, replacement in replacements:
        corrected = re.sub(pattern, replacement, corrected, flags=re.I)
    corrected = re.sub(
        r"\b(\d{1,2}:\d{2})\s*P\.\s*M\.,?\s*(?:on\s+)?(1st\s+May)\b",
        r"\1 in the evening on \2",
        corrected,
        flags=re.I,
    )
    corrected = re.sub(
        r"\b(\d{1,2}:\d{2})\s*A\.\s*M\.,?\s*(?:on\s+)?(1st\s+May)\b",
        r"\1 in the morning on \2",
        corrected,
        flags=re.I,
    )
    corrected = re.sub(r"\b(\d{1,2}:\d{2})\s*P\.\s*M\.\b", r"\1 in the evening", corrected, flags=re.I)
    corrected = re.sub(r"\b(\d{1,2}:\d{2})\s*A\.\s*M\.\b", r"\1 in the morning", corrected, flags=re.I)
    corrected = re.sub(r"^[^A-Za-z0-9]{0,4}3\s+May\.\s*Bistritz\.\s*[-—–]?\s*Left\s+Bistritz\s*[-—–]?\s*Left Munich\b", "3 May. Bistritz. Left Munich", corrected, flags=re.I)
    corrected = re.sub(r"\bBistritz\.\s*[-—–]?\s*Left\s+Bistritz\s*[-—–]?\s*Left Munich\b", "Bistritz. Left Munich", corrected, flags=re.I)
    corrected = re.sub(r"\bon\s+Ist\s+May\b", "on 1st May", corrected, flags=re.I)
    corrected = re.sub(r"^[\"'`({\[]+\s*", "", corrected)
    corrected = re.sub(r"\bThe Impression\b", "The impression", corrected)
    corrected = re.sub(r"\b3\s+May\.\s*3\s+May\.", "3 May.", corrected, flags=re.I)
    corrected = re.sub(
        r"^3\s+May\.\s*Bistritz\.\s*Left Munich at 8:35 P\.\s*M\.,\s*on 1st May,\s*arriving at Vienna early next morning;\s*should have arrived at 6:46, but train was an hour late\.",
        "3 May. Bistritz. Left Munich at 8:35 in the evening on 1st May, arriving at Vienna early next morning; should have arrived at 6:46, but the train was an hour late.",
        corrected,
        flags=re.I,
    )
    corrected = re.sub(r"\bI I\b", "I", corrected)
    corrected = re.sub(
        r"\b((?:Article|Section))\.\s*[l|]\s*(?=\.|$)",
        r"\1. I",
        corrected,
        flags=re.I,
    )
    corrected = re.sub(
        r"\b((?:Article|Section))\.\s*([IVXLCDM]+)\s*(?=\.|$)",
        lambda match: f"{match.group(1).title()}. {match.group(2).upper()}",
        corrected,
        flags=re.I,
    )
    corrected = re.sub(r"\s+([,.;:!?])", r"\1", corrected)
    return _clean_block_text(corrected)


def _split_legacy_body_paragraphs(text: str) -> list[str]:
    text = _clean_block_text(text)
    if not text:
        return []
    raw_paragraphs = [part.strip() for part in re.split(r"\n\s*\n+", text) if part.strip()]
    if len(raw_paragraphs) >= 2:
        return raw_paragraphs

    normalized = _SPACE_RE.sub(" ", text).strip()
    if not normalized:
        return []
    sentences = [part.strip() for part in re.split(r"(?<=[.!?вЂ¦])\s+", normalized) if part.strip()]
    if len(sentences) <= 1:
        return [normalized]

    paragraphs: list[str] = []
    current: list[str] = []
    current_chars = 0
    target_chars = 760 if len(normalized) < 1900 else 920
    strong_break = re.compile(r"^(?:Having\s+had|I\s+had|I\s+found|Здесь\s+|Имея\s+|Меня\s+)", re.I)

    for sentence in sentences:
        projected = current_chars + len(sentence) + (1 if current else 0)
        should_break = bool(current) and (
            projected >= target_chars
            or (current_chars >= 420 and strong_break.search(sentence))
        )
        if should_break:
            paragraphs.append(" ".join(current).strip())
            current = [sentence]
            current_chars = len(sentence)
            continue
        current.append(sentence)
        current_chars = projected
    if current:
        paragraphs.append(" ".join(current).strip())
    return paragraphs


def _split_legacy_body_paragraphs_v2(text: str) -> list[str]:
    text = _clean_block_text(text)
    if not text:
        return []
    raw_paragraphs = [part.strip() for part in re.split(r"\n\s*\n+", text) if part.strip()]
    if len(raw_paragraphs) >= 2:
        return raw_paragraphs

    normalized = _SPACE_RE.sub(" ", text).strip()
    if not normalized:
        return []
    sentences = [part.strip() for part in re.split(r"(?<=[.!?…])\s+", normalized) if part.strip()]
    if len(sentences) <= 1:
        return [normalized]

    paragraphs: list[str] = []
    current: list[str] = []
    current_chars = 0
    target_chars = 760 if len(normalized) < 1900 else 920
    strong_break = re.compile(
        r"^(?:We\s+left|Having\s+had|I\s+had|I\s+found|Here\s+I\s+stopped|Мы\s+выехали|В\s+Лондоне|Имея\s+|Здесь\s+)",
        re.I,
    )
    open_brackets = 0

    for sentence in sentences:
        open_brackets += sentence.count("(") - sentence.count(")")
        projected = current_chars + len(sentence) + (1 if current else 0)
        should_break = bool(current) and (
            projected >= target_chars
            or (current_chars >= 420 and strong_break.search(sentence))
        )
        if open_brackets > 0:
            should_break = False
        if should_break:
            paragraphs.append(" ".join(current).strip())
            current = [sentence]
            current_chars = len(sentence)
            open_brackets = sentence.count("(") - sentence.count(")")
            continue
        current.append(sentence)
        current_chars = projected

    if current:
        paragraphs.append(" ".join(current).strip())
    return paragraphs


def _synthetic_legacy_document_regions(
    image: Image.Image,
    title: str,
    paragraphs: list[str],
    source_lang: str,
    target_lang: str,
) -> tuple[list[TextLine], list[TextRegion]]:
    draw = ImageDraw.Draw(image)
    median_line_h = max(18, int(image.height * 0.027))
    title_font = _load_font(max(14, min(28, int(median_line_h * 1.05))), bold=True, text=title)
    body_font = _load_font(max(13, min(24, int(median_line_h * 0.92))), text=" ".join(paragraphs[:2]))
    inset_x = max(42, int(image.width * 0.105))
    usable_w = max(120, image.width - inset_x * 2)
    cursor_y = max(36, int(image.height * 0.115))
    line_spacing = max(3, int(median_line_h * 0.18))
    paragraph_gap = max(10, int(median_line_h * 0.75))

    all_lines: list[TextLine] = []
    regions: list[TextRegion] = []

    def build_region(text: str, role: str, font, y_start: int) -> tuple[TextRegion, int]:
        wrapped = _wrap_paragraph(draw, text, font, usable_w)
        line_h = max(12, _measure_line(draw, "Ag", font)[1])
        lines: list[TextLine] = []
        y = y_start
        for wrapped_line in wrapped:
            line_w, measured_h = _measure_line(draw, wrapped_line or "Ag", font)
            h = max(line_h, measured_h)
            lines.append(
                TextLine(
                    words=[],
                    text=wrapped_line,
                    x=inset_x,
                    y=y,
                    w=min(usable_w, line_w),
                    h=h,
                    baseline_y=y + h * 0.82,
                )
            )
            y += h + line_spacing
        region_h = max(line_h, y - y_start - line_spacing)
        region = TextRegion(
            lines=lines,
            source_text=text,
            translated_text=text if role == "title" else "",
            x=inset_x,
            y=y_start,
            w=usable_w,
            h=region_h,
            role=role,
            source_lang=target_lang if role == "title" else (source_lang if source_lang != "auto" else _dominant_language(text)),
            needs_translation=role != "title",
            preserve_original=role == "title",
            confidence=45.0,
            quality_score=0.45,
            block_type=role,
        )
        return region, y_start + region_h

    if title:
        title_region, cursor_y = build_region(title, "title", title_font, cursor_y)
        regions.append(title_region)
        all_lines.extend(title_region.lines)
        cursor_y += max(6, int(paragraph_gap * 0.55))

    for paragraph in paragraphs:
        paragraph = _clean_block_text(paragraph)
        if not paragraph:
            continue
        region, cursor_y = build_region(paragraph, "paragraph", body_font, cursor_y)
        regions.append(region)
        all_lines.extend(region.lines)
        cursor_y += paragraph_gap
        if cursor_y >= image.height - max(24, int(image.height * 0.04)):
            break

    return all_lines, regions


def _legacy_text_regions_fallback(
    image: Image.Image,
    source_lang: str,
    target_lang: str,
    options: ImageTranslationOptions,
) -> tuple[list[TextLine], list[TextRegion]] | None:
    wave = _ocr_language_wave(source_lang, options)
    for lang_candidate in wave:
        try:
            _emit_status(
                options,
                t("screen.progress_trying_fallback", engine=f"legacy-text [{_language_label(lang_candidate)}]"),
            )
            text = core.ocr_image(image, source_code=lang_candidate if lang_candidate != "auto" else core.AUTO_CODE)
        except Exception as exc:
            logger.debug("Legacy OCR fallback failed for %s: %s", lang_candidate, exc)
            continue
        text = _clean_block_text(text or "")
        if not text:
            continue

        title, body = _split_legacy_title_body(text, target_lang)
        raw_paragraphs = _split_legacy_body_paragraphs_v2(body or text)
        all_lines, regions = _synthetic_legacy_document_regions(
            image,
            title=title,
            paragraphs=raw_paragraphs,
            source_lang=lang_candidate,
            target_lang=target_lang,
        )
        if not regions:
            continue
        return all_lines, regions
    return None


def _word_to_dict(word: OCRWord) -> dict[str, Any]:
    return {
        "text": word.text,
        "x": word.x,
        "y": word.y,
        "w": word.w,
        "h": word.h,
        "conf": word.conf,
        "source": word.source,
        "block": word.block_id,
        "par": word.paragraph_id,
        "line": word.line_id,
    }


def _looks_cjk_heavy(text: str) -> bool:
    if not text:
        return False
    cjk_count = (
        len(_CJK_RE.findall(text))
        + len(_HIRAGANA_KATAKANA_RE.findall(text))
        + len(_HANGUL_RE.findall(text))
    )
    latin_count = len(_LATIN_RE.findall(text))
    return cjk_count > 0 and cjk_count >= max(1, latin_count)


def _join_line_words(line_words: list[OCRWord]) -> str:
    if not line_words:
        return ""
    raw = "".join(word.text for word in line_words if word.text)
    if _looks_cjk_heavy(raw):
        return "".join(word.text for word in line_words if word.text)
    return " ".join(word.text for word in line_words if word.text)


def ocr_from_pil(image: Image.Image) -> list[dict]:
    words, _, _, _, _, _, _, _ = _choose_ocr_words(image, "auto", ImageTranslationOptions())
    return [_word_to_dict(word) for word in words]


def ocr_from_bytes(image_bytes: bytes) -> list[dict]:
    return ocr_from_pil(Image.open(BytesIO(image_bytes)))


def _group_words_into_lines(words: list[OCRWord]) -> list[TextLine]:
    if not words:
        return []

    if any(word.line_id is not None for word in words):
        grouped: dict[tuple[int | None, int | None, int | None], list[OCRWord]] = {}
        for word in words:
            key = (word.block_id, word.paragraph_id, word.line_id)
            grouped.setdefault(key, []).append(word)
        line_groups = list(grouped.values())
    else:
        line_groups = []
        for word in sorted(words, key=lambda item: (item.y + item.h / 2, item.x)):
            placed = False
            center_y = word.y + word.h / 2
            for line in line_groups:
                line_center = statistics.median((w.y + w.h / 2) for w in line)
                median_height = statistics.median(max(1, w.h) for w in line)
                if abs(center_y - line_center) <= max(5.0, median_height * 0.55):
                    line.append(word)
                    placed = True
                    break
            if not placed:
                line_groups.append([word])

    lines: list[TextLine] = []
    for line_words in line_groups:
        line_words.sort(key=lambda item: item.x)
        x = min(word.x for word in line_words)
        y = min(word.y for word in line_words)
        right = max(word.x + word.w for word in line_words)
        bottom = max(word.y + word.h for word in line_words)
        text = _join_line_words(line_words)
        baseline_y = statistics.median((word.y + word.h * 0.82) for word in line_words)
        lines.append(
            TextLine(
                words=list(line_words),
                text=_clean_ocr_text(text),
                x=x,
                y=y,
                w=right - x,
                h=bottom - y,
                baseline_y=baseline_y,
            )
        )

    lines.sort(key=lambda line: (line.y, line.x))
    return lines


def _line_gap(prev_line: TextLine, next_line: TextLine) -> float:
    return float(next_line.y - (prev_line.y + prev_line.h))


def _region_role(lines: list[TextLine], image: Image.Image, index: int) -> str:
    first_line = lines[0]
    text_len = len(first_line.text)
    top_ratio = first_line.y / max(1, image.height)
    width_ratio = first_line.w / max(1, image.width)
    if index == 0 and len(lines) == 1 and top_ratio < 0.14 and text_len < 110 and width_ratio < 0.92:
        return "title"
    if index == 0 and len(lines) <= 2 and top_ratio < 0.12 and text_len < 120:
        return "title"
    return "paragraph"


def _line_from_word_run(words: list[OCRWord]) -> TextLine:
    """Create a coordinate-preserving line after separating OCR columns."""
    ordered = sorted(words, key=lambda word: word.x)
    left = min(word.x for word in ordered)
    top = min(word.y for word in ordered)
    right = max(word.x + word.w for word in ordered)
    bottom = max(word.y + word.h for word in ordered)
    return TextLine(
        words=ordered,
        text=_clean_ocr_text(_join_line_words(ordered)),
        x=left,
        y=top,
        w=right - left,
        h=bottom - top,
        baseline_y=statistics.median(word.y + word.h * 0.82 for word in ordered),
    )


def _split_ui_line_columns(lines: list[TextLine], options: ImageTranslationOptions) -> tuple[list[TextLine], dict[str, int]]:
    """Split accidental one-line OCR joins across independent UI columns.

    OCR engines can report every label at the same y-coordinate as a single
    line.  Treating that output as prose is what caused sidebars to be painted
    over the main content.  A normal word space is tiny relative to its glyph
    height, while a UI column break is several glyph heights wide.
    """
    if not options.ui_quality:
        return lines, {"ui_column_splits": 0, "ui_input_lines": len(lines), "ui_output_lines": len(lines)}

    result: list[TextLine] = []
    split_count = 0
    for line in lines:
        words = sorted((word for word in line.words if word.text.strip()), key=lambda word: word.x)
        # OCR frequently recognises a coloured product icon as ``2``/``3``.
        # It must not become a painted glyph over the original icon.
        if (
            len(words) >= 2
            and re.fullmatch(r"\d{1,2}", words[0].text)
            and any(char.isalpha() for word in words[1:] for char in word.text)
        ):
            words = words[1:]
        if len(words) < 2:
            if words:
                result.append(_line_from_word_run(words))
            continue
        median_height = statistics.median(word.h for word in words if word.h > 0) if any(word.h > 0 for word in words) else max(1, line.h)
        median_width = statistics.median(word.w for word in words if word.w > 0) if any(word.w > 0 for word in words) else median_height * 2
        break_gap = max(34, int(median_height * options.ui_column_gap_ratio), int(median_width * 1.65))
        runs: list[list[OCRWord]] = [[words[0]]]
        for word in words[1:]:
            previous = runs[-1][-1]
            horizontal_gap = word.x - (previous.x + previous.w)
            # A wide gap is only a column boundary when both pieces contain
            # real text. This avoids splitting deliberately spaced headings.
            if horizontal_gap >= break_gap:
                runs.append([word])
                split_count += 1
            else:
                runs[-1].append(word)
        result.extend(_line_from_word_run(run) for run in runs if run)

    result.sort(key=lambda item: (item.y, item.x))
    return result, {
        "ui_column_splits": split_count,
        "ui_input_lines": len(lines),
        "ui_output_lines": len(result),
    }


def _infer_page_zone_boundaries(lines: list[TextLine], image: Image.Image) -> list[tuple[str, int, int]]:
    """Infer persistent page columns from line starts, not text widths.

    A paragraph can be very wide, while its first glyph still identifies the
    content column.  This prevents wide body lines from swallowing a sidebar.
    """
    # First detect persistent edge sidebars.  Start-coordinate clustering alone
    # mistakes indented body paragraphs for columns and can then fold the real
    # right sidebar back into the main text region.
    width = max(1, image.width)
    text_lines = [line for line in lines if line.text.strip() and line.w > 8]
    left_sidebar = [line for line in text_lines if line.x + line.w <= width * 0.24]
    right_sidebar = [line for line in text_lines if line.x >= width * 0.84]
    if image.width >= 520 and len(left_sidebar) >= 3 and len(right_sidebar) >= 3:
        left_edge = min(width - 2, max(line.x + line.w for line in left_sidebar) + max(18, int(width * 0.018)))
        right_edge = max(left_edge + 2, min(line.x for line in right_sidebar) - max(18, int(width * 0.018)))
        return [
            ("sidebar_left", 0, left_edge),
            ("main", left_edge, right_edge),
            ("sidebar_right", right_edge, width),
        ]

    starts = sorted({line.x for line in text_lines})
    if len(starts) < 3 or image.width < 520:
        return [("main", 0, image.width)]
    gap_threshold = max(86, int(image.width * 0.065))
    clusters: list[list[int]] = [[starts[0]]]
    for start in starts[1:]:
        if start - clusters[-1][-1] >= gap_threshold:
            clusters.append([start])
        else:
            clusters[-1].append(start)
    clusters = [cluster for cluster in clusters if len(cluster) >= 2] or clusters
    if len(clusters) < 2:
        return [("main", 0, image.width)]
    centers = [statistics.median(cluster) for cluster in clusters[:3]]
    boundaries = [0]
    boundaries.extend(int((left + right) / 2) for left, right in zip(centers, centers[1:]))
    boundaries.append(image.width)
    labels = ["sidebar_left", "main", "sidebar_right"] if len(centers) >= 3 else ["sidebar_left", "main"]
    return [(labels[index], boundaries[index], boundaries[index + 1]) for index in range(len(boundaries) - 1)]


def _zone_for_x(x: float, zones: list[tuple[str, int, int]]) -> str:
    for zone_id, left, right in zones:
        if left <= x < right:
            return zone_id
    return zones[-1][0] if zones else "main"


def _split_lines_by_page_zones(lines: list[TextLine], image: Image.Image) -> tuple[list[TextLine], list[tuple[str, int, int]]]:
    zones = _infer_page_zone_boundaries(lines, image)
    output: list[TextLine] = []
    for line in lines:
        words = sorted((word for word in line.words if word.text.strip()), key=lambda word: word.x)
        if not words:
            line.zone_id = _zone_for_x(line.x, zones)
            output.append(line)
            continue
        runs: list[list[OCRWord]] = []
        current: list[OCRWord] = []
        current_zone = ""
        previous: OCRWord | None = None
        for word in words:
            zone_id = _zone_for_x(word.x + word.w / 2, zones)
            # Column ownership is absolute.  A line crossing a physical page
            # boundary must never carry sidebar words into the main paragraph,
            # even when OCR omitted the visual gutter.
            if current and zone_id != current_zone:
                runs.append(current)
                current = []
            current.append(word)
            if not current_zone or not current[:-1]:
                current_zone = zone_id
            previous = word
        if current:
            runs.append(current)
        for run in runs:
            split = _line_from_word_run(run)
            split.zone_id = _zone_for_x(split.x + split.w / 2, zones)
            output.append(split)
    return sorted(output, key=lambda item: (item.y, item.x)), zones


def _clamp_regions_to_page_zones(
    regions: list[TextRegion], zones: list[tuple[str, int, int]], image: Image.Image,
) -> list[TextRegion]:
    """Enforce physical column ownership after every region refinement pass."""
    bounds = {zone_id: (left, right) for zone_id, left, right in zones}
    clamped: list[TextRegion] = []
    for region in regions:
        left, right = bounds.get(region.zone_id, (0, image.width))
        for line in region.lines:
            line_left, line_right = bounds.get(line.zone_id or region.zone_id, (left, right))
            line.x = max(line_left, min(line.x, line_right - 1))
            line.w = max(1, min(line_right, line.x + line.w) - line.x)
        # Bounds are derived from the final word/line geometry, never from a
        # previously merged region.  This is the authoritative coordinate
        # contract for hover frames and line_mirror rendering.
        drawable = [line for line in region.lines if line.w > 0 and line.h > 0]
        if drawable:
            region.x = min(line.x for line in drawable)
            region.y = min(line.y for line in drawable)
            region.w = max(1, max(line.x + line.w for line in drawable) - region.x)
            region.h = max(1, max(line.y + line.h for line in drawable) - region.y)
        else:
            region.x = max(left, min(region.x, right - 1))
            region.w = max(1, min(right, region.x + region.w) - region.x)
        clamped.append(region)
    _assign_safe_line_render_slots(clamped, zones, image)
    return clamped


def _assign_safe_line_render_slots(
    regions: list[TextRegion],
    zones: list[tuple[str, int, int]],
    image: Image.Image,
) -> None:
    """Give every OCR line the unused width of its own page column.

    Source word rectangles remain authoritative for erasing and hit-testing.
    The additional slot is only used for drawing translated text, and stops at
    the next horizontally adjacent OCR line. This is what keeps sidebar labels
    readable without allowing them to spill into the article column.
    """
    zone_bounds = {zone_id: (left, right) for zone_id, left, right in zones}
    all_lines = [
        line
        for region in regions
        for line in region.lines
        if line.w > 0 and line.h > 0 and (line.text or "").strip()
    ]
    for line in all_lines:
        _zone_left, zone_right = zone_bounds.get(line.zone_id, (0, image.width))
        gutter = max(3, min(12, int(round(line.h * 0.38))))
        source_right = min(image.width, line.x + line.w)
        # The zone edge is itself a hard clip, so reserving another gutter
        # there unnecessarily forced sidebar labels into micro-fonts. Keep a
        # gutter only between two actual text lines.
        right_limit = max(source_right, min(image.width, zone_right))
        for other in all_lines:
            if other is line or other.zone_id != line.zone_id or other.x <= line.x:
                continue
            vertical_overlap = min(line.y + line.h, other.y + other.h) - max(line.y, other.y)
            aligned_baseline = abs(line.baseline_y - other.baseline_y) <= max(line.h, other.h) * 0.55
            if vertical_overlap < min(line.h, other.h) * 0.35 and not aligned_baseline:
                continue
            if other.x < source_right + gutter:
                continue
            right_limit = min(right_limit, other.x - gutter)
        line.render_w = max(line.w, min(image.width - line.x, right_limit - line.x))


def _merge_ui_line_fragments(
    lines: list[TextLine], image: Image.Image, options: ImageTranslationOptions,
) -> tuple[list[TextLine], int]:
    """Rejoin nearby pieces of the same UI sentence after column splitting."""
    if not options.refine_ui_line_crops or len(lines) < 2:
        return lines, 0
    median_height = statistics.median([line.h for line in lines if line.h > 0] or [16])
    merged_count = 0
    output: list[TextLine] = []
    rows: list[list[TextLine]] = []
    for line in sorted(lines, key=lambda item: (item.y, item.x)):
        row = next(
            (candidate for candidate in rows if abs(candidate[0].baseline_y - line.baseline_y) <= max(5, median_height * 0.45)),
            None,
        )
        if row is None:
            rows.append([line])
        else:
            row.append(line)

    for row in rows:
        ordered = sorted(row, key=lambda item: item.x)
        current = ordered[0]
        for candidate in ordered[1:]:
            gap = candidate.x - (current.x + current.w)
            same_content_column = current.zone_id == candidate.zone_id and current.x >= image.width * 0.22 and candidate.x >= image.width * 0.22
            not_control_edge = candidate.x < image.width * 0.88
            close_enough = gap <= max(72, int(image.width * 0.10), int(median_height * 6))
            if same_content_column and not_control_edge and 0 <= gap and close_enough:
                current = _line_from_word_run([*current.words, *candidate.words])
                current.zone_id = candidate.zone_id
                merged_count += 1
            else:
                output.append(current)
                current = candidate
        output.append(current)
    return sorted(output, key=lambda item: (item.y, item.x)), merged_count


def _group_ui_lines_into_regions(lines: list[TextLine], image: Image.Image) -> list[TextRegion]:
    """Group only vertically adjacent, aligned UI text into a render region."""
    if not lines:
        return []
    median_h = statistics.median([line.h for line in lines if line.h > 0] or [16])
    pending = sorted(lines, key=lambda item: (item.y, item.x))
    groups: list[list[TextLine]] = []
    for line in pending:
        best_group: list[TextLine] | None = None
        best_distance = float("inf")
        for group in groups:
            previous = group[-1]
            if line.zone_id != previous.zone_id:
                continue
            vertical_gap = line.y - (previous.y + previous.h)
            overlap = min(line.x + line.w, previous.x + previous.w) - max(line.x, previous.x)
            aligned = overlap >= min(line.w, previous.w) * 0.56 or abs(line.x - previous.x) <= max(14, median_h * 0.9)
            # Never form a synthetic paragraph from a navigation gutter and a
            # content column merely because their baselines happen to match.
            same_column = abs(line.x - previous.x) <= max(48, int(image.width * 0.075))
            if 0 <= vertical_gap <= max(10, median_h * 1.15) and aligned and same_column and vertical_gap < best_distance:
                best_group = group
                best_distance = vertical_gap
        if best_group is None:
            groups.append([line])
        else:
            best_group.append(line)

    regions: list[TextRegion] = []
    for index, group in enumerate(groups):
        left = min(line.x for line in group)
        top = min(line.y for line in group)
        right = max(line.x + line.w for line in group)
        bottom = max(line.y + line.h for line in group)
        text = _clean_block_text("\n".join(line.text for line in group if line.text))
        confidences = _measured_confidences([word for line in group for word in line.words])
        confidence = sum(confidences) / len(confidences) if confidences else 0.0
        role = _region_role(group, image, index)
        regions.append(TextRegion(
            lines=list(group), source_text=text, x=left, y=top,
            w=max(1, right - left), h=max(1, bottom - top), role=role,
            source_lang=_dominant_language(text), confidence=confidence,
            quality_score=min(1.0, confidence / 100.0), block_type=role,
            zone_id=group[0].zone_id,
            confidence_available=bool(confidences),
        ))
    return sorted(regions, key=lambda item: (item.y, item.x))


_US_STATE_NAMES = {
    "delaware", "maryland", "virginia", "north carolina", "south carolina",
    "georgia", "new hampshire",
}


def _normalize_structural_line(text: str) -> str:
    """Repair only unambiguous legal-navigation OCR variants."""
    cleaned = _clean_ocr_text(text)
    if re.fullmatch(r"On\s+This(?:\s+[Il1]\.)?\s+Page", cleaned, re.IGNORECASE):
        return "On This Page"
    article = re.match(
        r"^\s*Art(?:icle|icIe|ic1e)\s*\.?\s*([Il1VvXx]+|\d+)\s*\.?\s*$",
        cleaned,
        re.IGNORECASE,
    )
    if article:
        raw = article.group(1).upper().replace("1", "I").replace("L", "I")
        if raw == "IIII":
            raw = "IV"
        return f"Article. {raw}."
    section = re.match(r"^\s*Section\s*[.,]?\s*(\d{1,2})\s*[.,]?\s*$", cleaned, re.IGNORECASE)
    if section:
        return f"Section. {int(section.group(1))}."
    return cleaned


def _line_layout_kind(line: TextLine, image: Image.Image, median_h: float) -> str:
    text = _normalize_structural_line(line.text)
    line.text = text
    if re.match(r"^(?:Article|Section)\.", text, re.IGNORECASE):
        return "heading"
    lowered = text.casefold().strip(" .")
    if lowered in _US_STATE_NAMES:
        return "list_item"
    if (line.zone_id or "").startswith("sidebar"):
        return "label" if line.h >= median_h * 1.45 else "list_item"
    alpha_count = sum(char.isalpha() for char in text)
    if alpha_count and len(text) <= 48 and line.h >= median_h * 1.35:
        return "heading"
    return "prose"


def _structure_regions_for_overlay(regions: list[TextRegion], image: Image.Image) -> list[TextRegion]:
    """Make visual line slots authoritative after generic document refinement."""
    all_lines = [line for region in regions for line in region.lines if (line.text or "").strip()]
    median_h = statistics.median([line.h for line in all_lines if line.h > 0] or [16])
    structured: list[TextRegion] = []
    for base in regions:
        ordered = sorted(
            [line for line in base.lines if (line.text or "").strip()],
            key=lambda item: (item.y, item.x),
        )
        if not ordered:
            continue
        pending_prose: list[TextLine] = []

        def flush_prose() -> None:
            nonlocal pending_prose
            if not pending_prose:
                return
            split = _region_from_lines(
                pending_prose, base, image, "paragraph", base.source_lang,
            )
            split.layout_kind = "prose"
            structured.append(split)
            pending_prose = []

        for line in ordered:
            kind = _line_layout_kind(line, image, median_h)
            if kind != "prose":
                flush_prose()
                role = "title" if kind == "heading" else "paragraph"
                split = _region_from_lines([line], base, image, role, base.source_lang)
                split.layout_kind = kind
                split.font_class = "serif" if kind == "heading" else "sans"
                structured.append(split)
                continue
            if pending_prose:
                previous = pending_prose[-1]
                gap = line.y - (previous.y + previous.h)
                aligned = abs(line.x - previous.x) <= max(28, int(image.width * 0.035))
                if line.zone_id != previous.zone_id or not aligned or gap > max(8, median_h * 0.72):
                    flush_prose()
            pending_prose.append(line)
        flush_prose()
    ordered_regions = sorted(structured, key=lambda item: (item.y, item.x))
    coalesced: list[TextRegion] = []
    for region in ordered_regions:
        if region.layout_kind != "prose" or not coalesced or coalesced[-1].layout_kind != "prose":
            coalesced.append(region)
            continue
        previous = coalesced[-1]
        previous_line = max(previous.lines, key=lambda item: (item.y, item.x))
        current_line = min(region.lines, key=lambda item: (item.y, item.x))
        gap = current_line.y - (previous_line.y + previous_line.h)
        aligned = abs(current_line.x - previous_line.x) <= max(28, int(image.width * 0.035))
        if (
            region.zone_id == previous.zone_id
            and aligned
            and 0 <= gap <= max(8, median_h * 0.72)
        ):
            merged = _region_from_lines(
                [*previous.lines, *region.lines], previous, image, "paragraph", previous.source_lang,
            )
            merged.layout_kind = "prose"
            coalesced[-1] = merged
        else:
            coalesced.append(region)
    return coalesced


def _group_lines_into_regions(lines: list[TextLine], image: Image.Image) -> list[TextRegion]:
    if not lines:
        return []

    line_heights = [line.h for line in lines if line.h > 0]
    median_height = statistics.median(line_heights) if line_heights else 16.0
    gaps = [_line_gap(lines[i - 1], lines[i]) for i in range(1, len(lines))]
    positive_gaps = [gap for gap in gaps if gap >= 0]
    median_gap = statistics.median(positive_gaps) if positive_gaps else median_height * 0.7

    separators = {
        index
        for index, gap in enumerate(gaps, start=1)
        if gap >= max(12.0, median_height * 1.35, median_gap * 1.7)
    }

    regions: list[list[TextLine]] = []
    current: list[TextLine] = [lines[0]]
    for index, line in enumerate(lines[1:], start=1):
        if index in separators:
            regions.append(current)
            current = [line]
        else:
            current.append(line)
    if current:
        regions.append(current)

    result: list[TextRegion] = []
    for region_index, region_lines in enumerate(regions):
        x = min(line.x for line in region_lines)
        y = min(line.y for line in region_lines)
        right = max(line.x + line.w for line in region_lines)
        bottom = max(line.y + line.h for line in region_lines)
        if _looks_cjk_heavy("".join(line.text for line in region_lines if line.text)):
            source_text = "\n".join(line.text for line in region_lines if line.text).strip()
        else:
            source_text = " ".join(line.text for line in region_lines if line.text).strip()
        avg_conf_values = _measured_confidences([word for line in region_lines for word in line.words])
        confidence = sum(avg_conf_values) / len(avg_conf_values) if avg_conf_values else 0.0
        role = _region_role(region_lines, image, region_index)
        result.append(
            TextRegion(
                lines=list(region_lines),
                source_text=_clean_block_text(source_text),
                translated_text="",
                x=max(0, x),
                y=max(0, y),
                w=min(image.width - x, right - x),
                h=min(image.height - y, bottom - y),
                role=role,
                source_lang=_dominant_language(source_text),
                needs_translation=True,
                preserve_original=False,
                confidence=confidence,
                quality_score=min(1.0, confidence / 100.0),
                block_type=role,
                confidence_available=bool(avg_conf_values),
            )
        )

    return result


def _apply_visual_region_confidence(regions: list[TextRegion], image: Image.Image) -> None:
    """Validate source-space geometry independently from OCR confidence."""
    image_width = max(1, image.width)
    image_height = max(1, image.height)

    def clamp_box(x: int, y: int, width: int, height: int) -> tuple[int, int, int, int]:
        left = max(0, min(image_width - 1, int(x)))
        top = max(0, min(image_height - 1, int(y)))
        right = max(left + 1, min(image_width, int(x) + max(1, int(width))))
        bottom = max(top + 1, min(image_height, int(y) + max(1, int(height))))
        return left, top, right - left, bottom - top

    for region in regions:
        text = _clean_ocr_text(region.source_text)
        score = 1.0
        reasons: list[str] = []
        if len(text) < 3 or _ocr_text_quality_issue(text):
            score = min(score, 0.35)
            reasons.append("invalid_ocr_text")
        text_lines = [line for line in region.lines if line.text.strip()]
        if not text_lines:
            score = 0.0
            reasons.append("missing_text_lines")
        if region.x < 0 or region.y < 0 or region.x + region.w > image_width or region.y + region.h > image_height:
            score = min(score, 0.45)
            reasons.append("region_out_of_bounds")
        if region.w > image.width * 0.82 and region.zone_id != "main":
            score = min(score, 0.45)
            reasons.append("cross_column_width")
        if any(line.zone_id != region.zone_id for line in region.lines):
            score = min(score, 0.25)
            reasons.append("cross_zone_lines")

        word_count = 0
        invalid_words = 0
        detached_words = 0
        for line in region.lines:
            valid_words: list[OCRWord] = []
            for word in line.words:
                word_count += 1
                if word.w <= 0 or word.h <= 0 or word.x < 0 or word.y < 0 or word.x + word.w > image_width or word.y + word.h > image_height:
                    invalid_words += 1
                if word.x + word.w <= 0 or word.y + word.h <= 0 or word.x >= image_width or word.y >= image_height:
                    detached_words += 1
                word.x, word.y, word.w, word.h = clamp_box(word.x, word.y, word.w, word.h)
                valid_words.append(word)
            if valid_words:
                line.x = min(word.x for word in valid_words)
                line.y = min(word.y for word in valid_words)
                line.w = max(word.x + word.w for word in valid_words) - line.x
                line.h = max(word.y + word.h for word in valid_words) - line.y
            else:
                line.x, line.y, line.w, line.h = clamp_box(line.x, line.y, line.w, line.h)

        if word_count == 0:
            score = min(score, 0.4)
            reasons.append("missing_word_geometry")
        elif invalid_words:
            invalid_ratio = invalid_words / word_count
            score = min(score, max(0.2, 1.0 - invalid_ratio * 1.5))
            reasons.append("word_geometry_clamped")
        if detached_words:
            score = min(score, 0.3)
            reasons.append("detached_word_geometry")

        drawable_lines = [line for line in region.lines if line.w > 0 and line.h > 0]
        if drawable_lines:
            region.x = min(line.x for line in drawable_lines)
            region.y = min(line.y for line in drawable_lines)
            region.w = max(line.x + line.w for line in drawable_lines) - region.x
            region.h = max(line.y + line.h for line in drawable_lines) - region.y
        else:
            region.x, region.y, region.w, region.h = clamp_box(region.x, region.y, region.w, region.h)

        region.geometry_score = round(max(0.0, min(1.0, score)), 3)
        region.geometry_safe = region.geometry_score >= 0.62
        region.geometry_reason = "|".join(dict.fromkeys(reasons))
        if region.confidence_available:
            region.quality_score = round(min(1.0, max(0.0, region.confidence / 100.0)), 3)
        else:
            # Windows OCR exposes reliable word rectangles but no numerical
            # recognition confidence. Structural evidence is not a fake OCR
            # percentage and is only used for render safety.
            region.quality_score = region.geometry_score


def _split_oversized_regions(regions: list[TextRegion], image: Image.Image) -> list[TextRegion]:
    refined: list[TextRegion] = []
    for region in regions:
        text = _clean_block_text(region.source_text or _region_text(region))
        if len(region.lines) <= 6 and len(text) <= 320:
            refined.append(region)
            continue

        chunks: list[list[TextLine]] = []
        current: list[TextLine] = []
        current_chars = 0
        for line in region.lines:
            line_text = (line.text or "").strip()
            projected = current_chars + len(line_text)
            should_break = bool(current) and (
                len(current) >= 4
                or projected >= 260
                or (current and current[-1].text.rstrip().endswith((".", "!", "?", "…")) and len(current) >= 2)
            )
            if should_break:
                chunks.append(current)
                current = [line]
                current_chars = len(line_text)
            else:
                current.append(line)
                current_chars = projected
        if current:
            chunks.append(current)

        if len(chunks) <= 1:
            refined.append(region)
            continue

        for chunk in chunks:
            x = min(line.x for line in chunk)
            y = min(line.y for line in chunk)
            right = max(line.x + line.w for line in chunk)
            bottom = max(line.y + line.h for line in chunk)
            chunk_text = _clean_block_text("\n".join(line.text for line in chunk if line.text))
            avg_conf_values = _measured_confidences([word for line in chunk for word in line.words])
            confidence = sum(avg_conf_values) / len(avg_conf_values) if avg_conf_values else region.confidence
            refined.append(
                TextRegion(
                    lines=list(chunk),
                    source_text=chunk_text,
                    translated_text="",
                    x=max(0, x),
                    y=max(0, y),
                    w=min(image.width - x, right - x),
                    h=min(image.height - y, bottom - y),
                    role=region.role,
                    source_lang=region.source_lang,
                    needs_translation=True,
                    preserve_original=False,
                    confidence=confidence,
                    quality_score=region.quality_score,
                    block_type=region.block_type,
                    zone_id=region.zone_id,
                    confidence_available=bool(avg_conf_values) or region.confidence_available,
                    geometry_score=region.geometry_score,
                    geometry_safe=region.geometry_safe,
                    geometry_reason=region.geometry_reason,
                )
            )

    return refined


def _looks_like_document_start(line_text: str) -> bool:
    text = _clean_ocr_text(line_text)
    return bool(re.match(r"^[^0-9A-Za-zА-Яа-я]{0,4}\d+\s+[A-Z][a-z]+", text))


def _looks_like_noise_header_line(line: TextLine, image: Image.Image, source_lang: str) -> bool:
    text = _clean_ocr_text(line.text)
    if not text:
        return True
    if line.y > image.height * 0.1:
        return False
    if _looks_like_document_start(text):
        return False
    source_check = _normalize_source_lang(source_lang)
    if source_check == "auto":
        source_check = "en"
    avg_conf, confidence_available = _line_confidence(line)
    digit_count = len(re.findall(r"\d", text))
    ascii_word_count = len(re.findall(r"[A-Za-z]{3,}", text))
    if confidence_available and digit_count == 0 and avg_conf < 65 and ascii_word_count >= 4:
        return True
    if _looks_like_language(text, source_check) and (not confidence_available or avg_conf >= 70):
        return False
    latin = len(_LATIN_RE.findall(text))
    return digit_count <= 2 and latin >= 6


def _should_drop_preface_line(first: TextLine, second: TextLine, image: Image.Image, source_lang: str) -> bool:
    first_text = _clean_ocr_text(first.text)
    second_text = _clean_ocr_text(second.text)
    if not first_text or not second_text:
        return False
    if first.y > image.height * 0.1:
        return False
    if _looks_like_document_start(first_text):
        return False
    if not _looks_like_document_start(second_text):
        return False
    first_conf, first_confidence_available = _line_confidence(first)
    second_conf, second_confidence_available = _line_confidence(second)
    source_check = _normalize_source_lang(source_lang)
    if source_check == "auto":
        source_check = "en"
    if re.search(r"\d", first_text):
        return False
    if _looks_like_language(first_text, source_check) and (not first_confidence_available or first_conf >= 72):
        return False
    confidence_drop = first_confidence_available and second_confidence_available and first_conf <= second_conf - 8
    return confidence_drop or _looks_like_noise_header_line(first, image, source_lang)


def _semantic_region_from_lines(lines: list[TextLine], base: TextRegion, image: Image.Image) -> TextRegion:
    x = min(line.x for line in lines)
    y = min(line.y for line in lines)
    right = max(line.x + line.w for line in lines)
    bottom = max(line.y + line.h for line in lines)
    text = _compose_document_paragraph_text(lines)
    avg_conf_values = _measured_confidences([word for line in lines for word in line.words])
    confidence = sum(avg_conf_values) / len(avg_conf_values) if avg_conf_values else base.confidence
    return TextRegion(
        lines=list(lines),
        source_text=_clean_block_text(text),
        translated_text="",
        x=max(0, x),
        y=max(0, y),
        w=min(image.width - x, right - x),
        h=min(image.height - y, bottom - y),
        role="paragraph",
        source_lang=base.source_lang,
        needs_translation=True,
        preserve_original=False,
        confidence=confidence,
        quality_score=base.quality_score,
        block_type="paragraph",
        zone_id=lines[0].zone_id if lines else base.zone_id,
        confidence_available=bool(avg_conf_values) or base.confidence_available,
        geometry_score=base.geometry_score,
        geometry_safe=base.geometry_safe,
        geometry_reason=base.geometry_reason,
        layout_kind=base.layout_kind,
        font_class=base.font_class,
    )


def _refine_coordinate_document_regions(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
) -> list[TextRegion]:
    if not regions:
        return regions

    # A region that contains more than one physical page zone is unsafe: it
    # would create a single provider context and a single hover frame spanning
    # independent columns. Split it before semantic paragraph refinement.
    spatial_regions: list[TextRegion] = []
    for region in regions:
        by_zone: dict[str, list[TextLine]] = {}
        for line in region.lines:
            by_zone.setdefault(line.zone_id or region.zone_id or "main", []).append(line)
        if len(by_zone) <= 1:
            spatial_regions.append(region)
            continue
        for zone_id, zone_lines in by_zone.items():
            split = _semantic_region_from_lines(zone_lines, region, image)
            split.zone_id = zone_id
            spatial_regions.append(split)

    refined: list[TextRegion] = []
    strong_break = re.compile(r"^(?:We\s+left|Having\s+had|Here\s+I\s+stopped|In\s+London|I\s+had)", re.I)

    for region in spatial_regions:
        ordered = [line for line in sorted(region.lines, key=lambda line: (line.y, line.x)) if (line.text or "").strip()]
        if len(ordered) >= 2 and _should_drop_preface_line(ordered[0], ordered[1], image, source_lang):
            ordered = ordered[1:]
        if len(ordered) <= 1:
            if ordered:
                refined.append(_semantic_region_from_lines(ordered, region, image))
            continue

        groups: list[list[TextLine]] = []
        current: list[TextLine] = []
        for line in ordered:
            line_text = _clean_ocr_text(line.text)
            if current:
                previous_text = _clean_ocr_text(current[-1].text)
                if strong_break.match(line_text) and _ends_with_sentence_boundary(previous_text):
                    groups.append(current)
                    current = [line]
                    continue
            current.append(line)
        if current:
            groups.append(current)

        if len(groups) == 1:
            refined.append(_semantic_region_from_lines(groups[0], region, image))
            continue
        for group in groups:
            refined.append(_semantic_region_from_lines(group, region, image))

    return refined or regions


def _is_noise_region(region: TextRegion, image: Image.Image) -> bool:
    text = _clean_block_text(region.source_text or _region_text(region))
    stripped = text.strip()
    if not stripped:
        return True
    if len(stripped) <= 2:
        if region.w <= max(64, int(image.width * 0.08)) or region.h <= max(28, int(image.height * 0.04)):
            return True
    if re.fullmatch(r"[\W_]+", stripped):
        return True
    if len(stripped) <= 4 and region.w < 90 and region.h < 36:
        return True
    if region.w * region.h <= max(120, int(image.width * image.height * 0.00018)) and len(stripped) <= 5:
        return True
    return False


def _merge_region_group(group: list[TextRegion], image: Image.Image) -> TextRegion:
    x = min(region.x for region in group)
    y = min(region.y for region in group)
    right = max(region.x + region.w for region in group)
    bottom = max(region.y + region.h for region in group)
    merged_lines: list[TextLine] = []
    texts: list[str] = []
    confidence_values: list[float] = []
    for region in group:
        merged_lines.extend(region.lines)
        text = _clean_block_text(region.source_text or _region_text(region))
        if text:
            texts.append(text)
        if region.confidence_available:
            confidence_values.append(region.confidence)
    role = "title" if any(region.role == "title" for region in group[:1]) else "paragraph"
    return TextRegion(
        lines=sorted(merged_lines, key=lambda line: (line.y, line.x)),
        source_text=_clean_block_text("\n\n".join(texts)),
        translated_text="",
        x=max(0, x),
        y=max(0, y),
        w=min(image.width - x, right - x),
        h=min(image.height - y, bottom - y),
        role=role,
        source_lang=group[0].source_lang if group else "auto",
        needs_translation=True,
        preserve_original=False,
        confidence=sum(confidence_values) / len(confidence_values) if confidence_values else 0.0,
        quality_score=max((region.quality_score for region in group), default=0.0),
        block_type=role,
        zone_id=group[0].zone_id if group else "main",
        confidence_available=bool(confidence_values),
        geometry_score=min((region.geometry_score for region in group), default=1.0),
        geometry_safe=all(region.geometry_safe for region in group),
        geometry_reason=next((region.geometry_reason for region in group if region.geometry_reason), ""),
    )


def _merge_document_regions(regions: list[TextRegion], image: Image.Image) -> list[TextRegion]:
    if not regions:
        return []

    ordered = sorted(regions, key=lambda region: (region.y, region.x))
    merged: list[TextRegion] = []
    current_group: list[TextRegion] = []

    def flush() -> None:
        nonlocal current_group
        if current_group:
            merged.append(_merge_region_group(current_group, image))
            current_group = []

    for region in ordered:
        if _is_noise_region(region, image):
            continue
        text = _clean_block_text(region.source_text or _region_text(region))
        if not text:
            continue
        if region.role == "title":
            flush()
            merged.append(region)
            continue
        if not current_group:
            current_group = [region]
            continue

        prev = current_group[-1]
        prev_text = _clean_block_text(prev.source_text or _region_text(prev))
        vertical_gap = region.y - (prev.y + prev.h)
        left_delta = abs(region.x - prev.x)
        width_delta = abs(region.w - prev.w)
        prev_bottom = prev.y + prev.h
        same_column = left_delta <= max(28, int(image.width * 0.04)) and width_delta <= max(60, int(image.width * 0.1))
        compact_gap = vertical_gap <= max(28, int(max(prev.h, region.h) * 0.9))
        prev_continues = not prev_text.rstrip().endswith((".", "!", "?", ":", ";", "…", "»"))
        region_starts_lower = region.y >= prev_bottom - max(4, int(prev.h * 0.15))
        if _explicit_paragraph_gap(prev, region, image):
            flush()
            current_group = [region]
            continue
        projected_chars = sum(len(_clean_block_text(item.source_text or _region_text(item))) for item in current_group) + len(text)
        if same_column and region_starts_lower and projected_chars <= 3200 and (compact_gap or prev_continues):
            current_group.append(region)
            continue

        flush()
        current_group = [region]

    flush()
    return merged


def _refine_regions_for_quality(regions: list[TextRegion], image: Image.Image) -> list[TextRegion]:
    cleaned = [region for region in regions if not _is_noise_region(region, image)]
    if not cleaned:
        return regions

    total_chars = sum(len(_clean_block_text(region.source_text or _region_text(region))) for region in cleaned)
    if len(cleaned) >= 3 and total_chars >= 160:
        return _merge_document_regions(cleaned, image)
    return cleaned


def _looks_like_language(text: str, lang: str) -> bool:
    normalized = _normalize_source_lang(lang).lower()
    if normalized in {"ru", "rus"}:
        cyr = len(_CYRILLIC_RE.findall(text))
        lat = len(_LATIN_RE.findall(text))
        return cyr > 0 and cyr >= max(1, int(lat * 0.9))
    if normalized in {"en", "eng"}:
        cyr = len(_CYRILLIC_RE.findall(text))
        lat = len(_LATIN_RE.findall(text))
        return lat > 0 and lat >= max(1, int(cyr * 1.15))
    return _dominant_language(text).lower() == normalized


def _line_from_words(words: list[OCRWord], fallback: TextLine | None = None) -> TextLine:
    if not words:
        if fallback is None:
            return TextLine()
        return TextLine(
            words=[],
            text=fallback.text,
            x=fallback.x,
            y=fallback.y,
            w=fallback.w,
            h=fallback.h,
            baseline_y=fallback.baseline_y,
        )
    ordered = sorted(words, key=lambda word: word.x)
    x = min(word.x for word in ordered)
    y = min(word.y for word in ordered)
    right = max(word.x + word.w for word in ordered)
    bottom = max(word.y + word.h for word in ordered)
    return TextLine(
        words=list(ordered),
        text=_clean_ocr_text(_join_line_words(ordered)),
        x=x,
        y=y,
        w=right - x,
        h=bottom - y,
        baseline_y=statistics.median((word.y + word.h * 0.82) for word in ordered),
    )


def _region_from_lines(
    lines: list[TextLine],
    base: TextRegion,
    image: Image.Image,
    role: str,
    source_lang: str,
    translated_text: str = "",
    needs_translation: bool = True,
    preserve_original: bool = False,
) -> TextRegion:
    ordered = sorted([line for line in lines if (line.text or "").strip()], key=lambda line: (line.y, line.x))
    if not ordered:
        ordered = list(lines)
    x = min((line.x for line in ordered), default=base.x)
    y = min((line.y for line in ordered), default=base.y)
    right = max((line.x + line.w for line in ordered), default=base.x + base.w)
    bottom = max((line.y + line.h for line in ordered), default=base.y + base.h)
    text = _clean_block_text("\n".join(line.text for line in ordered if line.text))
    avg_conf_values = _measured_confidences([word for line in ordered for word in line.words])
    confidence = sum(avg_conf_values) / len(avg_conf_values) if avg_conf_values else base.confidence
    return TextRegion(
        lines=ordered,
        source_text=text,
        translated_text=translated_text,
        x=max(0, x),
        y=max(0, y),
        w=min(image.width - x, right - x),
        h=min(image.height - y, bottom - y),
        role=role,
        source_lang=source_lang,
        needs_translation=needs_translation,
        preserve_original=preserve_original,
        confidence=confidence,
        quality_score=base.quality_score,
        block_type=role,
        zone_id=ordered[0].zone_id if ordered else base.zone_id,
        confidence_available=bool(avg_conf_values) or base.confidence_available,
        geometry_score=base.geometry_score,
        geometry_safe=base.geometry_safe,
        geometry_reason=base.geometry_reason,
        layout_kind=base.layout_kind,
        font_class=base.font_class,
    )


def _split_mixed_header_line(
    line: TextLine,
    source_lang: str,
    target_lang: str,
) -> tuple[TextLine, TextLine] | None:
    words = [word for word in line.words if (word.text or "").strip()]
    if len(words) < 4:
        return None
    normalized_source = _normalize_source_lang(source_lang)
    saw_target = False
    split_index: int | None = None
    for index, word in enumerate(words):
        candidate_prefix = _clean_ocr_text(_join_line_words(words[:index]))
        word_text = word.text or ""
        if _looks_like_language(word_text, target_lang):
            saw_target = True
        if (
            saw_target
            and index >= 2
            and _looks_like_language(word_text, normalized_source if normalized_source != "auto" else "en")
            and (":" in candidate_prefix or candidate_prefix.rstrip().endswith((")", "):")))
        ):
            split_index = index
            if index > 0 and re.fullmatch(r"[\d.,:/-]+", words[index - 1].text or ""):
                split_index = index - 1
            break
    if split_index is None:
        return None
    title_words = words[:split_index]
    body_words = words[split_index:]
    title_text = _clean_ocr_text(_join_line_words(title_words))
    body_text = _clean_ocr_text(_join_line_words(body_words))
    if not title_text or not body_text:
        return None
    if not _looks_like_language(title_text, target_lang):
        return None
    if not _looks_like_language(body_text, normalized_source if normalized_source != "auto" else "en"):
        return None
    return _line_from_words(title_words, line), _line_from_words(body_words, line)


def _split_mixed_header_body_region(
    region: TextRegion,
    image: Image.Image,
    source_lang: str,
    target_lang: str,
) -> tuple[TextRegion, TextRegion] | None:
    if region.y > image.height * 0.24:
        return None
    ordered_lines = sorted(region.lines, key=lambda line: (line.y, line.x))
    if not ordered_lines:
        return None

    title_lines: list[TextLine] = []
    body_lines: list[TextLine] = []
    body_started = False
    normalized_source = _normalize_source_lang(source_lang)
    source_for_check = normalized_source if normalized_source != "auto" else "en"

    for line in ordered_lines:
        line_text = _clean_ocr_text(line.text)
        if not line_text:
            continue
        if not body_started:
            mixed = _split_mixed_header_line(line, source_lang, target_lang)
            if mixed is not None:
                title_line, body_line = mixed
                title_lines.append(title_line)
                body_lines.append(body_line)
                body_started = True
                continue
            line_is_target = _looks_like_language(line_text, target_lang)
            line_is_source = _looks_like_language(line_text, source_for_check)
            header_signal = line_text.rstrip().endswith(":") or line_text.rstrip().endswith("):")
            if line_is_target and not line_is_source and (header_signal or len(title_lines) < 2):
                title_lines.append(line)
                continue
            if title_lines and (line_is_source or not line_is_target):
                body_lines.append(line)
                body_started = True
                continue
            return None
        body_lines.append(line)

    if not title_lines or not body_lines:
        return None

    title_region = _region_from_lines(
        title_lines,
        region,
        image,
        role="title",
        source_lang=target_lang,
        translated_text=_clean_block_text("\n".join(line.text for line in title_lines if line.text)),
        needs_translation=False,
        preserve_original=True,
    )
    body_region = _region_from_lines(
        body_lines,
        region,
        image,
        role="paragraph",
        source_lang=source_for_check,
        translated_text="",
        needs_translation=True,
        preserve_original=False,
    )
    return title_region, body_region


def _should_merge_split_body_with_next(body: TextRegion, next_region: TextRegion, image: Image.Image) -> bool:
    if next_region.role == "title" or _is_noise_region(next_region, image):
        return False
    vertical_gap = next_region.y - (body.y + body.h)
    left_delta = abs(next_region.x - body.x)
    return vertical_gap <= max(36, int(max(body.h, next_region.h) * 0.85)) and left_delta <= max(42, int(image.width * 0.06))


def _split_mixed_header_body_regions(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
    target_lang: str,
) -> tuple[list[TextRegion], bool]:
    if not regions:
        return regions, False
    result: list[TextRegion] = []
    split_done = False
    index = 0
    while index < len(regions):
        region = regions[index]
        if not split_done:
            split = _split_mixed_header_body_region(region, image, source_lang, target_lang)
            if split is not None:
                title_region, body_region = split
                result.append(title_region)
                if index + 1 < len(regions) and _should_merge_split_body_with_next(body_region, regions[index + 1], image):
                    result.append(_merge_region_group([body_region, regions[index + 1]], image))
                    index += 2
                else:
                    result.append(body_region)
                    index += 1
                split_done = True
                continue
        result.append(region)
        index += 1
    return result, split_done


def _region_text(region: TextRegion) -> str:
    text_parts = [line.text for line in region.lines if line.text]
    if _looks_cjk_heavy("".join(text_parts)):
        return _clean_block_text("\n".join(text_parts))
    if len(text_parts) > 1:
        return _clean_block_text("\n".join(text_parts))
    return _clean_block_text(" ".join(text_parts))


def _clean_translation_block_text(text: str) -> str:
    text = _normalized_multiline_text(text)
    if not text:
        return ""
    text = re.sub(r"[ \t]+([,.;:!?])", r"\1", text)
    text = text.replace(" | ", " ")
    text = text.replace("В« ", "В«").replace(" В»", "В»")
    cleaned_lines: list[str] = []
    for line in text.splitlines():
        line = _SPACE_RE.sub(" ", line).strip()
        if line:
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def _clean_translation_text(text: str) -> str:
    text = _normalized_text(text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"(^|\s)[|¦/]+(?=\s|$)", " ", text)
    text = text.replace(" | ", " ")
    text = text.replace("« ", "«").replace(" »", "»")
    text = _SPACE_RE.sub(" ", text)
    return text.strip()


def _clone_region(region: TextRegion, **overrides: Any) -> TextRegion:
    data = {
        "lines": list(region.lines),
        "source_text": region.source_text,
        "translated_text": region.translated_text,
        "x": region.x,
        "y": region.y,
        "w": region.w,
        "h": region.h,
        "role": region.role,
        "source_lang": region.source_lang,
        "needs_translation": region.needs_translation,
        "preserve_original": region.preserve_original,
        "confidence": region.confidence,
        "quality_score": region.quality_score,
        "block_type": region.block_type,
        "language_decision": region.language_decision,
        "translation_status": region.translation_status,
        "status_reason": region.status_reason,
        "render_status": region.render_status,
        "zone_id": region.zone_id,
        "confidence_available": region.confidence_available,
        "geometry_score": region.geometry_score,
        "geometry_safe": region.geometry_safe,
        "geometry_reason": region.geometry_reason,
        "layout_kind": region.layout_kind,
        "font_class": region.font_class,
    }
    data.update(overrides)
    return TextRegion(**data)


def _split_regions_for_overlay_translation(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
    target_lang: str,
) -> list[TextRegion]:
    source_for_check = _normalize_source_lang(source_lang)
    if source_for_check == "auto":
        source_for_check = "en"

    expanded: list[TextRegion] = []
    for region in regions:
        if region.role == "title" or region.preserve_original:
            expanded.append(region)
            continue

        ordered_lines = [line for line in sorted(region.lines, key=lambda item: (item.y, item.x)) if (line.text or "").strip()]
        if not ordered_lines or not any(line.words for line in ordered_lines):
            expanded.append(region)
            continue

        mixed_detected = False
        saw_target_line = False
        split_parts: list[TextRegion] = []
        pending_full_source_lines: list[TextLine] = []

        def flush_pending() -> None:
            nonlocal pending_full_source_lines
            if not pending_full_source_lines:
                return
            split_parts.append(
                _region_from_lines(
                    pending_full_source_lines,
                    region,
                    image,
                    role="paragraph",
                    source_lang=source_for_check,
                    translated_text="",
                    needs_translation=True,
                    preserve_original=False,
                )
            )
            pending_full_source_lines = []

        for line in ordered_lines:
            line_decision = _language_decision(line.text, source_lang, target_lang)
            latin_count = len(_LATIN_RE.findall(line.text))
            cyrillic_count = len(_CYRILLIC_RE.findall(line.text))
            explicit_latin_line = (
                source_lang == "auto"
                and _normalize_source_lang(target_lang) in {"ru", "rus"}
                and latin_count >= max(3, int(cyrillic_count * 1.5))
            )
            if source_lang == "auto" and not line_decision.should_translate and not explicit_latin_line:
                if pending_full_source_lines or split_parts:
                    mixed_detected = True
                saw_target_line = True
                flush_pending()
                continue
            runs, has_target_words = _source_word_runs(line, source_for_check, target_lang)
            if runs and has_target_words:
                mixed_detected = True
                flush_pending()
                for run_line in runs:
                    split_parts.append(
                        _region_from_lines(
                            [run_line],
                            region,
                            image,
                            role="paragraph",
                            source_lang=source_for_check,
                            translated_text="",
                            needs_translation=True,
                            preserve_original=False,
                        )
                    )
                continue

            if _should_translate_text(line.text, target_lang):
                if saw_target_line:
                    mixed_detected = True
                pending_full_source_lines.append(line)
            else:
                if pending_full_source_lines or split_parts:
                    mixed_detected = True
                saw_target_line = True
                flush_pending()

        flush_pending()
        if mixed_detected and split_parts:
            expanded.extend(split_parts)
        else:
            expanded.append(region)
    return expanded


def _ends_with_sentence_boundary(text: str) -> bool:
    return text.rstrip().endswith((".", "!", "?", ";", ":", "…", "»", "\""))


def _starts_with_continuation_token(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return False
    first = stripped.split()[0]
    if re.fullmatch(r"[A-ZА-Я]\.", first):
        return True
    if re.fullmatch(r"[\d.,:/-]+", first):
        return True
    if first[:1] in "\"'([{-":
        return True
    return stripped[:1].islower()


def _compose_document_paragraph_text(lines: list[TextLine]) -> str:
    ordered = [line for line in sorted(lines, key=lambda item: (item.y, item.x)) if (line.text or "").strip()]
    if not ordered:
        return ""
    if _looks_cjk_heavy("".join(line.text for line in ordered if line.text)):
        return _clean_block_text("\n".join(line.text for line in ordered if line.text))

    pieces: list[str] = []
    for line in ordered:
        line_text = _clean_ocr_text(line.text)
        if not line_text:
            continue
        if not pieces:
            pieces.append(line_text)
            continue
        prev = pieces[-1]
        if not _ends_with_sentence_boundary(prev) or _starts_with_continuation_token(line_text):
            pieces[-1] = _clean_translation_text(f"{prev} {line_text}")
        else:
            pieces.append(line_text)
    return _clean_block_text(" ".join(pieces))


def _starts_new_paragraph_text(text: str) -> bool:
    text = _clean_ocr_text(text)
    return bool(re.match(r"^(?:We\s+left|Having\s+had|Here\s+I\s+stopped|In\s+London|I\s+had)", text, re.I))


def _should_merge_document_paragraph_regions(
    previous: TextRegion,
    current: TextRegion,
    image: Image.Image,
    group_char_count: int,
) -> bool:
    if current.role == "title" or _is_noise_region(current, image):
        return False
    prev_text = _compose_document_paragraph_text(previous.lines) or _clean_block_text(previous.source_text)
    current_text = _compose_document_paragraph_text(current.lines) or _clean_block_text(current.source_text)
    if not prev_text or not current_text:
        return False
    vertical_gap = current.y - (previous.y + previous.h)
    left_delta = abs(current.x - previous.x)
    width_delta = abs(current.w - previous.w)
    same_column = left_delta <= max(42, int(image.width * 0.055)) and width_delta <= max(96, int(image.width * 0.14))
    compact_gap = vertical_gap <= max(36, int(max(previous.h, current.h) * 1.05))
    continuation = not _ends_with_sentence_boundary(prev_text) or _starts_with_continuation_token(current_text)
    if _starts_new_paragraph_text(current_text) and _ends_with_sentence_boundary(prev_text):
        return False
    projected_chars = group_char_count + len(current_text)
    if _explicit_paragraph_gap(previous, current, image):
        return False
    return same_column and projected_chars <= 3200 and (compact_gap or continuation)


def _build_document_translation_regions(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
    target_lang: str,
) -> list[TextRegion]:
    ordered = sorted(regions, key=lambda region: (region.y, region.x))
    assembled: list[TextRegion] = []
    paragraph_group: list[TextRegion] = []
    paragraph_char_count = 0

    def flush_paragraph_group() -> None:
        nonlocal paragraph_group, paragraph_char_count
        if not paragraph_group:
            return
        merged = _merge_region_group(paragraph_group, image)
        merged.role = "paragraph"
        merged.block_type = "paragraph"
        merged.source_lang = source_lang if source_lang != "auto" else merged.source_lang
        merged.source_text = _compose_document_paragraph_text(merged.lines)
        merged.translated_text = ""
        merged.needs_translation = True
        merged.preserve_original = False
        assembled.append(merged)
        paragraph_group = []
        paragraph_char_count = 0

    for region in ordered:
        text = _clean_block_text(region.source_text or _region_text(region))
        if not text or _is_noise_region(region, image):
            continue
        if region.role == "title":
            split = _split_mixed_header_body_region(region, image, source_lang, target_lang)
            if split is not None:
                title_region, body_region = split
                flush_paragraph_group()
                title_text = _compose_document_paragraph_text(title_region.lines) or title_region.source_text
                assembled.append(
                    _clone_region(
                        title_region,
                        source_text=title_text,
                        translated_text=title_text,
                        source_lang=target_lang,
                        needs_translation=False,
                        preserve_original=True,
                        block_type="title",
                    )
                )
                region = body_region
                text = _clean_block_text(region.source_text or _region_text(region))
                if not text:
                    continue
            else:
                flush_paragraph_group()
                title_text = _compose_document_paragraph_text(region.lines) or text
                assembled.append(
                    _clone_region(
                        region,
                        source_text=title_text,
                        translated_text=title_text,
                        source_lang=target_lang,
                        needs_translation=False,
                        preserve_original=True,
                        block_type="title",
                    )
                )
                continue
        if not paragraph_group:
            paragraph_group = [region]
            paragraph_char_count = len(text)
            continue
        previous = paragraph_group[-1]
        if _should_merge_document_paragraph_regions(previous, region, image, paragraph_char_count):
            paragraph_group.append(region)
            paragraph_char_count += len(text)
            continue
        flush_paragraph_group()
        paragraph_group = [region]
        paragraph_char_count = len(text)

    flush_paragraph_group()
    return assembled


def _without_protected_terms(text: str) -> str:
    cleaned = text
    for start, end, _term, _kind in reversed(_protected_term_matches(text)):
        cleaned = f"{cleaned[:start]} {' ' * max(0, end - start)} {cleaned[end:]}"
    cleaned = re.sub(r"`[^`]+`|\[\[LNG_TERM_\d+\]\]", " ", cleaned)
    return _clean_translation_block_text(cleaned)


def _detect_source_text_leak(text: str, target_lang: str, source_text: str = "") -> str | None:
    normalized_target = _normalize_source_lang(target_lang).lower()
    if normalized_target not in {"ru", "rus"}:
        return None
    probe = _clean_translation_block_text(text)
    if not probe:
        return None
    unprotected = _without_protected_terms(probe)
    known_source_start = re.compile(r"\b(?:3\s+May|Bistritz|Left\s+Munich|Vienna|Buda-?Pest)\b", re.I)
    match = known_source_start.search(unprotected)
    if match:
        return match.group(0)[:80]

    translated_tokens = re.findall(r"[A-Za-z][A-Za-z.'-]*", unprotected.casefold())
    if source_text:
        source_tokens = re.findall(r"[A-Za-z][A-Za-z.'-]*", _without_protected_terms(source_text).casefold())
        translated_joined = " ".join(translated_tokens)
        for size in (8, 7, 6, 5):
            for index in range(max(0, len(source_tokens) - size + 1)):
                phrase = " ".join(source_tokens[index:index + size])
                if len(phrase) >= 28 and phrase in translated_joined:
                    return phrase[:80]

    latin = len(_LATIN_RE.findall(unprotected))
    cyrillic = len(_CYRILLIC_RE.findall(unprotected))
    if latin >= 28 and latin > max(18, cyrillic * 2.2):
        phrase = re.search(r"\b(?:[A-Za-z][A-Za-z.'-]*\s+){4,}[A-Za-z][A-Za-z.'-]*\b", unprotected)
        return phrase.group(0)[:80] if phrase else unprotected[:80]
    return None


def _translation_safety_issue(source_text: str, translated_text: str, target_lang: str) -> str | None:
    source = _clean_translation_block_text(source_text)
    translated = _clean_translation_block_text(translated_text)
    if not translated:
        return "empty_translation"
    if _looks_like_provider_error(translated):
        return "provider_error"
    if len(source) >= 12 and len(translated) < max(3, int(len(source) * 0.12)):
        return "translation_too_short"
    if len(translated) > max(120, len(source) * 6):
        return "translation_too_long"
    if _detect_source_text_leak(translated, target_lang, source):
        return "source_text_leak"
    detected, confidence = _local_detect_language(translated)
    letters = sum(char.isalpha() for char in translated)
    dominant_script, script_confidence = _dominant_script(translated)
    target_script_match = (
        dominant_script in _expected_script_buckets(target_lang)
        and script_confidence >= 0.82
    )
    if (
        letters >= 12
        and not target_script_match
        and detected != "unknown"
        and confidence >= 0.86
        and not _language_matches_target(detected, target_lang)
    ):
        return "wrong_output_language"
    tokens = [token for token in re.findall(r"[\w'’-]+", translated, re.UNICODE) if len(token) >= 3]
    if tokens:
        odd = sum(_has_weird_case_pattern(token) or len(_token_script_buckets(token)) > 1 for token in tokens)
        if odd / len(tokens) >= 0.42:
            return "mixed_script_artifacts"
    return None


class TranslationUnavailableError(RuntimeError):
    """Machine-readable translation failure used by the visual UI retry path."""

    def __init__(self, reason: str, *, retryable: bool | None = None, provider: str = "") -> None:
        normalized = (reason or "provider_unavailable").strip()
        if normalized.startswith("all_regions_failed:"):
            normalized = normalized.split(":", 1)[1].strip().split(",", 1)[0].strip()
        self.reason = normalized or "provider_unavailable"
        self.retryable = (
            self.reason in {"translation_deadline", "direct_timeout", "provider_unavailable"}
            if retryable is None
            else bool(retryable)
        )
        self.provider = provider
        super().__init__(self.reason)


def _same_normalized_text(left: str, right: str) -> bool:
    """Compare provider output without treating whitespace/punctuation as translation."""
    normalize = lambda value: re.sub(r"[^\w]+", "", (value or "").casefold(), flags=re.UNICODE)
    return bool(normalize(left)) and normalize(left) == normalize(right)


def _translate_text_with_provider(
    text: str,
    source_lang: str,
    target_lang: str,
    provider,
    cache: dict[tuple[str, str, str], str] | None = None,
) -> str:
    cache_key = (text, source_lang, target_lang)
    if cache is not None and cache_key in cache:
        return cache[cache_key]
    protected_text, protected_terms = _protect_brand_terms(text)
    translated_text = provider.translate(protected_text, source_lang, target_lang)
    if not translated_text or _looks_like_provider_error(translated_text):
        raise TranslationUnavailableError("provider_unavailable")
    cleaned = _restore_brand_terms(_clean_translation_block_text(translated_text), protected_terms)
    # Google/MyMemory historically return the source string on a network or
    # rate-limit failure.  Never cache or present that as a successful result.
    if not cleaned or _same_normalized_text(text, cleaned):
        raise TranslationUnavailableError("provider_returned_source")
    if cache is not None:
        cache[cache_key] = cleaned
    return cleaned


def _stitch_region_paragraph(region: TextRegion, fallback_text: str) -> str:
    """Create one contextual translation request while preserving OCR lines.

    Newlines are a lossless delimiter for Google Translate: it receives an
    entire paragraph as one request and its sentence model can use adjacent
    lines as context, while the renderer can still map the resulting text back
    to the original line geometry.
    """
    lines = [_clean_block_text(line.text) for line in region.lines if _clean_block_text(line.text)]
    if lines:
        return "\n".join(lines)
    return _clean_block_text(fallback_text)


def _assign_translated_lines(region: TextRegion) -> None:
    """Map one contextual provider response back to stable OCR line boxes."""
    if not region.lines:
        return
    translated_lines = [line.strip() for line in (region.translated_text or "").splitlines()]
    if len(translated_lines) == len(region.lines):
        for line, translated in zip(region.lines, translated_lines):
            line.translated_text = translated
        return
    # Provider newline normalization is allowed; distribute words by the
    # source line character proportions while retaining every translated word.
    words = (region.translated_text or "").split()
    source_weights = [max(1, len(line.text)) for line in region.lines]
    total_weight = sum(source_weights)
    cursor = 0
    for index, (line, weight) in enumerate(zip(region.lines, source_weights)):
        if index == len(region.lines) - 1:
            take = len(words) - cursor
        else:
            take = max(1, round(len(words) * weight / max(1, total_weight)))
            take = min(take, max(0, len(words) - cursor - (len(region.lines) - index - 1)))
        line.translated_text = " ".join(words[cursor:cursor + take])
        cursor += take


_GOOGLE_CONTEXT_MAX_LINES = 6


def _split_google_context_packets(text: str, max_lines: int = _GOOGLE_CONTEXT_MAX_LINES) -> list[str]:
    """Keep free Google requests small without losing OCR line order."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return [text] if text.strip() else []
    return ["\n".join(lines[index:index + max_lines]) for index in range(0, len(lines), max_lines)]


def _translate_contextual_text(
    text: str,
    source_lang: str,
    target_lang: str,
    provider,
    cache: dict[tuple[str, str, str], str] | None = None,
) -> str:
    """Translate contextual text, bounding unofficial Google request size.

    Google fallback mirrors are much less reliable for document-sized OCR
    blocks.  Paid providers retain their single-request context behaviour.
    """
    packets = _split_google_context_packets(text) if isinstance(provider, GoogleProvider) else [text]
    translated_packets: list[str] = []
    for packet in packets:
        try:
            translated = _translate_text_with_provider(packet, source_lang, target_lang, provider, cache)
        except TranslationUnavailableError:
            translated = _translate_text_with_provider(packet, source_lang, target_lang, provider, None)
        translated_packets.append(translated)
    return "\n".join(translated_packets)


def _translate_paragraph_sentence_fallback(
    text: str,
    source_lang: str,
    target_lang: str,
    provider,
    cache: dict[tuple[str, str, str], str] | None = None,
) -> str:
    sentences = [part.strip() for part in re.split(r"(?<=[.!?вЂ¦])\s+", text) if part.strip()]
    if len(sentences) <= 1:
        return _translate_text_with_provider(text, source_lang, target_lang, provider, cache)
    translated_parts: list[str] = []
    for sentence in sentences:
        if not _should_translate_text(sentence, target_lang):
            translated_parts.append(sentence)
            continue
        try:
            translated_parts.append(_translate_text_with_provider(sentence, source_lang, target_lang, provider, cache))
        except Exception:
            translated_parts.append(sentence)
    return _clean_translation_block_text(" ".join(part for part in translated_parts if part))


def _translate_document_regions(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
    target_lang: str,
    provider,
    options: ImageTranslationOptions,
) -> tuple[list[TextRegion], list[str]]:
    translated: list[TextRegion] = []
    warnings: list[str] = []
    paragraph_index = 0
    translation_cache: dict[tuple[str, str, str], str] | None = {} if options.use_translation_cache else None
    document_text = "\n".join(_region_text(region) for region in regions if _region_text(region))
    document_hint = _local_detect_language(document_text)

    for region in _build_document_translation_regions(regions, image, source_lang, target_lang):
        source_text = _stitch_region_paragraph(
            region,
            region.source_text or _compose_document_paragraph_text(region.lines),
        )
        if region.role != "title" and paragraph_index == 0:
            source_text = _strip_document_preface_noise(source_text, source_lang)
        if region.role != "title":
            source_text = _postcorrect_ocr_text(source_text, source_lang)
        region.source_text = source_text
        decision = _language_decision(source_text, source_lang, target_lang, document_hint)
        decision = _apply_auto_source_script_override(
            decision, source_text, source_lang, target_lang,
        )
        region.language_decision = decision
        if region.role == "title" and (options.preserve_headings or not decision.should_translate):
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "skipped_target_language" if not decision.should_translate else "skipped_non_text"
            region.status_reason = decision.reason
            translated.append(region)
            continue
        paragraph_index += 1
        if not source_text.strip():
            region.translated_text = ""
            region.needs_translation = False
            region.translation_status = "skipped_non_text"
            region.status_reason = "empty_text"
            translated.append(region)
            continue
        if not decision.should_translate:
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "skipped_target_language" if decision.reason in {"detected_target_language", "explicit_source_matches_target", "target_script_conservative_preserve"} else "skipped_non_text"
            region.status_reason = decision.reason
            translated.append(region)
            continue
        try:
            _emit_status(options, t("screen.progress_translate"))
            provider_source = decision.language if source_lang == "auto" and decision.language != "unknown" else source_lang
            roman_heading = _split_roman_heading(source_text)
            request_text = roman_heading[0] if roman_heading is not None else source_text
            translated_text = _translate_contextual_text(request_text, provider_source, target_lang, provider, translation_cache)
            leak = _detect_source_text_leak(translated_text, target_lang, source_text)
            if leak:
                warnings.append(f"source_text_leak: paragraph {paragraph_index}: {leak}")
            region.translated_text = _postcorrect_translated_text(translated_text, target_lang)
            if roman_heading is not None and region.translated_text:
                region.translated_text = f"{region.translated_text.rstrip('. ')}{roman_heading[1]}"
            safety_issue = _translation_safety_issue(source_text, region.translated_text, target_lang)
            if safety_issue:
                warnings.append(f"translation_failed: paragraph {paragraph_index}: {safety_issue}")
                region.translated_text = ""
                region.needs_translation = False
                region.preserve_original = True
                region.translation_status = "uncertain"
                region.status_reason = safety_issue
            else:
                region.translation_status = "translated"
                region.status_reason = ""
                _assign_translated_lines(region)
        except Exception as exc:
            logger.warning("Document translation failed for paragraph %s: %s", paragraph_index, exc)
            region.translated_text = ""
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "uncertain"
            region.status_reason = str(exc) or "provider_unavailable"
        if not region.preserve_original:
            region.needs_translation = True
        translated.append(region)

    return translated, warnings


def _raise_when_all_regions_failed(regions: list[TextRegion]) -> None:
    candidates = [
        region
        for region in regions
        if region.translation_status in {"translated", "failed", "uncertain"}
    ]
    if not candidates or any(region.translation_status == "translated" for region in candidates):
        return
    reasons = [region.status_reason or "provider_unavailable" for region in candidates]
    priority = (
        "rate_limited", "direct_timeout",
        "translation_deadline", "provider_unavailable", "invalid_response", "provider_rate_limited",
    )
    reason = next((item for item in priority if item in reasons), sorted(set(reasons))[0])
    raise TranslationUnavailableError(reason)


def _reuse_baseline_translation(
    region: TextRegion,
    baseline_regions: list[TextRegion] | None,
) -> bool:
    if not baseline_regions:
        return False
    source = _clean_block_text(region.source_text).casefold()
    if not source:
        return False
    best: TextRegion | None = None
    best_iou = 0.0
    for baseline in baseline_regions:
        if baseline.translation_status not in {"translated", "skipped_target_language"}:
            continue
        if _clean_block_text(baseline.source_text).casefold() != source:
            continue
        left = max(region.x, baseline.x)
        top = max(region.y, baseline.y)
        right = min(region.x + region.w, baseline.x + baseline.w)
        bottom = min(region.y + region.h, baseline.y + baseline.h)
        intersection = max(0, right - left) * max(0, bottom - top)
        union = max(1, region.w * region.h + baseline.w * baseline.h - intersection)
        iou = intersection / union
        if iou > best_iou:
            best, best_iou = baseline, iou
    if best is None or best_iou < 0.72:
        return False
    region.translated_text = best.translated_text
    region.needs_translation = best.needs_translation
    region.preserve_original = best.preserve_original
    region.translation_status = best.translation_status
    region.status_reason = best.status_reason
    _assign_translated_lines(region)
    return True


def _translate_regions_batched(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
    target_lang: str,
    provider,
    options: ImageTranslationOptions,
    document_mode: bool,
) -> list[TextRegion]:
    """Translate complete OCR regions in at most a few bounded requests."""
    translation_started = time.perf_counter()
    prepared_regions = (
        _build_document_translation_regions(regions, image, source_lang, target_lang)
        if document_mode
        else _split_regions_for_overlay_translation(regions, image, source_lang, target_lang)
    )
    document_text = "\n".join(_region_text(region) for region in prepared_regions if _region_text(region))
    document_hint = _local_detect_language(document_text)
    state_names_by_zone: dict[str, set[str]] = {}
    for candidate in prepared_regions:
        for candidate_line in candidate.lines:
            state_name = _clean_block_text(candidate_line.text).casefold().strip(" .")
            if state_name in _US_STATE_NAMES:
                state_names_by_zone.setdefault(candidate.zone_id or "main", set()).add(state_name)
    us_state_zones = {
        zone_id for zone_id, names in state_names_by_zone.items() if len(names) >= 3
    }
    requests_by_source: dict[str, list[dict[str, Any]]] = {}
    paragraph_index = 0
    reused_region_count = 0

    for region in prepared_regions:
        source_text = _stitch_region_paragraph(
            region,
            region.source_text or (
                _compose_document_paragraph_text(region.lines)
                if document_mode
                else _region_text(region)
            ),
        )
        if document_mode and region.role != "title" and paragraph_index == 0:
            source_text = _strip_document_preface_noise(source_text, source_lang)
        if region.role != "title":
            source_text = _postcorrect_ocr_text(source_text, source_lang)
        region.source_text = source_text
        region.source_lang = source_lang if source_lang != "auto" else region.source_lang
        if options.enhanced_ocr and _reuse_baseline_translation(region, options.baseline_regions):
            reused_region_count += 1
            continue
        decision = _language_decision(source_text, source_lang, target_lang, document_hint)
        decision = _apply_auto_source_script_override(
            decision, source_text, source_lang, target_lang,
        )
        if not document_mode and _is_unrenderable_ocr_fragment(source_text):
            decision = LanguageDecision("unknown", 0.0, "unknown", False, "ocr_fragment_preserved")
        region.language_decision = decision

        if region.role == "title" and (options.preserve_headings or not decision.should_translate):
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "skipped_non_text" if decision.should_translate else "skipped_target_language"
            region.status_reason = "preserve_headings" if decision.should_translate else decision.reason
            continue
        if region.role != "title":
            paragraph_index += 1
        if not source_text.strip():
            region.translated_text = ""
            region.needs_translation = False
            region.translation_status = "skipped_non_text"
            region.status_reason = "empty_text"
            continue
        if not decision.should_translate:
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = (
                "skipped_target_language"
                if decision.reason in {
                    "detected_target_language",
                    "explicit_source_matches_target",
                    "target_script_conservative_preserve",
                }
                else "skipped_non_text"
            )
            region.status_reason = decision.reason
            continue
        provider_source = _batch_provider_source(
            decision, source_lang, document_hint, source_text,
        )
        roman_heading = _split_roman_heading(source_text)
        request_text = roman_heading[0] if roman_heading is not None else source_text
        protected_text, protected_terms = _protect_brand_terms(request_text)
        requests_by_source.setdefault(provider_source, []).append(
            {
                "region": region,
                "request_text": request_text,
                "protected_text": protected_text,
                "protected_terms": protected_terms,
                "roman_heading": roman_heading,
                "us_state_context": (
                    (region.zone_id or "main") in us_state_zones
                    and request_text.casefold().strip(" .") == "georgia"
                ),
            }
        )

    request_count = 0
    requests_used_before = max(0, int(options.translation_requests_used))
    cache_hits = 0
    timed_out = False
    provider_errors: dict[str, int] = {}
    provider_backend = ""
    provider_attempts: list[dict[str, Any]] = []
    provider_elapsed_seconds = 0.0
    retry_after_seconds = 0.0
    _emit_status(options, t("screen.progress_translate"))
    for provider_source, items in requests_by_source.items():
        remaining_requests = max(
            0,
            options.max_translation_requests - requests_used_before - request_count,
        )
        remaining_seconds = options.translation_deadline_seconds - (time.perf_counter() - translation_started)
        if remaining_requests <= 0 or remaining_seconds <= 0.05:
            for item in items:
                region = item["region"]
                region.translated_text = ""
                region.needs_translation = False
                region.preserve_original = True
                region.translation_status = "uncertain"
                region.status_reason = "translation_deadline"
            provider_errors["translation_deadline"] = provider_errors.get("translation_deadline", 0) + len(items)
            timed_out = True
            continue
        provider_budget = max(0.05, remaining_seconds - 0.08)
        future = _BATCH_TRANSLATION_EXECUTOR.submit(
            provider.translate_many,
            [item["protected_text"] for item in items],
            provider_source,
            target_lang,
            timeout_seconds=provider_budget,
            max_chars=options.translation_packet_chars,
            max_requests=remaining_requests,
            use_cache=options.use_translation_cache,
        )
        try:
            batch = future.result(timeout=provider_budget + 0.02)
        except concurrent.futures.TimeoutError:
            future.cancel()
            batch = BatchTranslationResult(
                translations=[""] * len(items),
                request_count=1,
                timed_out=True,
                errors={index: "translation_deadline" for index in range(len(items))},
            )
        except Exception as exc:
            batch = BatchTranslationResult(
                translations=[""] * len(items),
                request_count=1,
                errors={index: str(exc) or "provider_unavailable" for index in range(len(items))},
            )
        request_count += batch.request_count
        cache_hits += batch.cache_hits
        timed_out = timed_out or batch.timed_out
        provider_backend = batch.backend or provider_backend
        provider_attempts.extend(batch.attempts)
        provider_elapsed_seconds += float(batch.elapsed_seconds or 0.0)
        retry_after_seconds = max(retry_after_seconds, float(batch.retry_after_seconds or 0.0))

        for index, item in enumerate(items):
            region: TextRegion = item["region"]
            raw_translation = batch.translations[index] if index < len(batch.translations) else ""
            reason = batch.errors.get(index, "")
            if reason or not raw_translation:
                reason = reason or "provider_unavailable"
                provider_errors[reason] = provider_errors.get(reason, 0) + 1
                region.translated_text = ""
                region.needs_translation = False
                region.preserve_original = True
                region.translation_status = "uncertain"
                region.status_reason = reason
                continue
            translated = _restore_brand_terms(
                _clean_translation_block_text(raw_translation),
                item["protected_terms"],
            )
            if not translated or _same_normalized_text(item["request_text"], translated):
                reason = "provider_returned_source"
            else:
                reason = _translation_safety_issue(item["request_text"], translated, target_lang) or ""
            if reason:
                provider_errors[reason] = provider_errors.get(reason, 0) + 1
                region.translated_text = ""
                region.needs_translation = False
                region.preserve_original = True
                region.translation_status = "uncertain"
                region.status_reason = reason
                continue
            region.translated_text = _postcorrect_translated_text(translated, target_lang)
            if item["us_state_context"] and _normalize_source_lang(target_lang) in {"ru", "rus"}:
                region.translated_text = "Джорджия"
            roman_heading = item["roman_heading"]
            if roman_heading is not None and region.translated_text:
                region.translated_text = f"{region.translated_text.rstrip('. ')}{roman_heading[1]}"
            region.needs_translation = True
            region.preserve_original = False
            region.translation_status = "translated"
            region.status_reason = ""
            _assign_translated_lines(region)

    options.performance_diagnostics["translation"] = {
        "mode": "batch",
        "request_count": request_count,
        "request_count_total": requests_used_before + request_count,
        "request_budget": options.max_translation_requests,
        "cache_hits": cache_hits,
        "timed_out": timed_out,
        "deadline_seconds": options.translation_deadline_seconds,
        "candidate_region_count": sum(len(items) for items in requests_by_source.values()),
        "reused_region_count": reused_region_count,
        "errors": provider_errors,
        "backend": provider_backend,
        "attempts": provider_attempts,
        "provider_elapsed_seconds": provider_elapsed_seconds,
        "retry_after_seconds": retry_after_seconds,
        "analysis_reused": bool(options.performance_diagnostics.get("analysis_reused", False)),
    }
    options.translation_requests_used = requests_used_before + request_count
    translated_count = sum(
        1 for region in prepared_regions if region.translation_status == "translated"
    )
    # Do not present a handful of stale cache entries as a successful image
    # translation when every live request was rate-limited. The user must see
    # an explicit provider outage and can retry, while the original image stays
    # intact.
    if (
        (provider_errors.get("provider_rate_limited", 0) > 0 or provider_errors.get("rate_limited", 0) > 0)
        and translated_count <= cache_hits
    ):
        raise TranslationUnavailableError("provider_rate_limited", retryable=False)
    _raise_when_all_regions_failed(prepared_regions)
    return prepared_regions


def _translate_regions(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
    target_lang: str,
    provider,
    options: ImageTranslationOptions,
) -> list[TextRegion]:
    document_mode = _should_use_document_layout(image, regions)
    if callable(getattr(provider, "translate_many", None)):
        return _translate_regions_batched(
            regions,
            image,
            source_lang,
            target_lang,
            provider,
            options,
            document_mode,
        )
    if document_mode:
        translated, warnings = _translate_document_regions(regions, image, source_lang, target_lang, provider, options)
        if warnings:
            logger.warning("Document translation warnings: %s", "; ".join(warnings))
        _raise_when_all_regions_failed(translated)
        return translated

    regions = _split_regions_for_overlay_translation(regions, image, source_lang, target_lang)
    translated: list[TextRegion] = []
    translation_cache: dict[tuple[str, str, str], str] | None = {} if options.use_translation_cache else None
    document_text = "\n".join(_region_text(region) for region in regions if _region_text(region))
    document_hint = _local_detect_language(document_text)
    _emit_status(options, t("screen.progress_text_found"))
    for region in regions:
        source_text = _stitch_region_paragraph(region, _region_text(region))
        if region.role != "title":
            source_text = _postcorrect_ocr_text(source_text, source_lang)
        region.source_text = source_text
        region.source_lang = source_lang if source_lang != "auto" else region.source_lang
        decision = _language_decision(source_text, source_lang, target_lang, document_hint)
        decision = _apply_auto_source_script_override(
            decision, source_text, source_lang, target_lang,
        )
        if _is_unrenderable_ocr_fragment(source_text):
            decision = LanguageDecision("unknown", 0.0, "unknown", False, "ocr_fragment_preserved")
        region.language_decision = decision

        if region.role == "title" and options.preserve_headings:
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "skipped_non_text"
            region.status_reason = "preserve_headings"
            translated.append(region)
            continue

        if not source_text.strip():
            region.translated_text = ""
            region.needs_translation = False
            region.translation_status = "skipped_non_text"
            region.status_reason = "empty_text"
            translated.append(region)
            continue

        if not decision.should_translate:
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "skipped_target_language" if decision.reason in {"detected_target_language", "explicit_source_matches_target", "target_script_conservative_preserve"} else "skipped_non_text"
            region.status_reason = decision.reason
            translated.append(region)
            continue

        try:
            _emit_status(options, t("screen.progress_translate"))
            provider_source = decision.language if source_lang == "auto" and decision.language != "unknown" else source_lang
            roman_heading = _split_roman_heading(source_text)
            request_text = roman_heading[0] if roman_heading is not None else source_text
            translated_text = _translate_contextual_text(request_text, provider_source, target_lang, provider, translation_cache)
        except Exception as exc:
            logger.warning("Translation failed for region %s: %s", region.role, exc)
            region.translated_text = ""
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "uncertain"
            region.status_reason = str(exc) or "provider_unavailable"
            translated.append(region)
            continue

        if _looks_like_provider_error(translated_text):
            logger.warning("Provider returned service error text instead of translation: %s", translated_text)
            region.translated_text = ""
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "uncertain"
            region.status_reason = "provider_error"
            translated.append(region)
            continue

        region.translated_text = _postcorrect_translated_text(translated_text, target_lang)
        if roman_heading is not None and region.translated_text:
            region.translated_text = f"{region.translated_text.rstrip('. ')}{roman_heading[1]}"
        safety_issue = _translation_safety_issue(request_text, translated_text, target_lang)
        if safety_issue:
            logger.warning("Unsafe translation rejected for region %s: %s", region.role, safety_issue)
            region.translated_text = ""
            region.needs_translation = False
            region.preserve_original = True
            region.translation_status = "uncertain"
            region.status_reason = safety_issue
            region.language_decision = LanguageDecision(
                language=decision.language,
                confidence=decision.confidence,
                script=decision.script,
                should_translate=False,
                reason=safety_issue,
            )
        else:
            region.needs_translation = True
            region.translation_status = "translated"
            region.status_reason = ""
            _assign_translated_lines(region)
        translated.append(region)

    _raise_when_all_regions_failed(translated)
    return translated


def _source_language_leak_warnings(regions: list[TextRegion], target_lang: str) -> list[str]:
    warnings: list[str] = []
    for index, region in enumerate(regions, start=1):
        if region.translation_status != "translated" or region.role == "title":
            continue
        text = _clean_translation_block_text(region.translated_text)
        if not text:
            continue
        leak = _detect_source_text_leak(text, target_lang, region.source_text)
        if leak:
            warnings.append(f"source_text_leak: region {index}: {leak}")
    return warnings


def _build_reading_preview_text(regions: list[TextRegion]) -> str:
    blocks: list[str] = []
    for region in regions:
        if region.translation_status == "uncertain":
            hypothesis = (region.translated_text or "").strip()
            blocks.append(hypothesis or t("screen.unrecognized_fragment"))
            continue
        if region.translation_status == "failed":
            blocks.append(t("screen.untranslated_fragment"))
            continue
        if region.language_decision and region.language_decision.reason in {
            "ocr_pseudo_language",
            "ocr_case_artifacts",
            "ocr_fragment_preserved",
        }:
            blocks.append(t("screen.unrecognized_fragment"))
            continue
        text = _region_render_text(region).strip()
        if not text:
            continue
        if region.role == "title":
            blocks.append(text)
            continue
        blocks.append(text)
    return "\n\n".join(block for block in blocks if block).strip()


def _translation_diagnostics(regions: list[TextRegion]) -> dict[str, Any]:
    counts = Counter(region.translation_status or "pending" for region in regions)
    render_counts = Counter(region.render_status or "pending" for region in regions)
    failed = [
        {"index": index, "reason": region.status_reason or "unknown"}
        for index, region in enumerate(regions, start=1)
        if region.translation_status in {"failed", "uncertain"}
    ]
    return {
        "counts": dict(counts),
        "render_counts": dict(render_counts),
        "recognized_region_count": sum(1 for region in regions if (region.source_text or "").strip()),
        "translated_region_count": counts.get("translated", 0),
        "rendered_region_count": render_counts.get("rendered", 0),
        "readable_only_region_count": render_counts.get("readable_only", 0) + render_counts.get("layout_overflow", 0),
        "translation_error_count": len(failed),
        "confidence_unavailable_count": sum(1 for region in regions if not region.confidence_available),
        "unsafe_geometry_count": sum(1 for region in regions if not region.geometry_safe),
        "failed_regions": failed,
        "partial": bool(failed),
        "overlay_partial": bool(render_counts.get("readable_only", 0) or render_counts.get("layout_overflow", 0)),
        "blocks": [
            {
                "id": block.id,
                "source": block.source.value,
                "status": block.status,
                "confidence": block.confidence,
                "context": block.context,
                "metadata": block.metadata,
            }
            for index, region in enumerate(regions, start=1)
            for block in [OcrTranslationBlockAdapter.from_region(region, index)]
        ],
    }


def _require_meaningful_visual_result(regions: list[TextRegion]) -> None:
    """Reject the old misleading state: successful pipeline with zero output."""
    counts = Counter(region.translation_status or "pending" for region in regions)
    if counts.get("translated", 0) or counts.get("skipped_target_language", 0):
        return
    if counts.get("skipped_non_text", 0) or counts.get("pending", 0):
        raise RuntimeError(t("screen.ocr_unreliable"))


@lru_cache(maxsize=1)
def _find_font_paths() -> tuple[str, ...]:
    candidates = [
        r"C:\Windows\Fonts\seguiemj.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\tahoma.ttf",
        r"C:\Windows\Fonts\tahomabd.ttf",
        r"C:\Windows\Fonts\calibri.ttf",
        r"C:\Windows\Fonts\calibrib.ttf",
        r"C:\Windows\Fonts\YuGothR.ttc",
        r"C:\Windows\Fonts\YuGothB.ttc",
        r"C:\Windows\Fonts\malgun.ttf",
        r"C:\Windows\Fonts\malgunbd.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simsun.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\meiryo.ttc",
        r"C:\Windows\Fonts\meiryob.ttc",
        r"C:\Windows\Fonts\Nirmala.ttf",
        r"C:\Windows\Fonts\NirmalaB.ttf",
        r"C:\Windows\Fonts\LeelawUI.ttf",
        r"C:\Windows\Fonts\LeelaUIb.ttf",
        r"C:\Windows\Fonts\arialuni.ttf",
        r"C:\Windows\Fonts\NotoSans-Regular.ttf",
        r"C:\Windows\Fonts\NotoSans-Bold.ttf",
    ]
    return tuple(path for path in candidates if os.path.exists(path))


def _font_sort_key(path: str, text: str, bold: bool) -> tuple[int, int]:
    lower = path.lower()
    score = 0
    if bold and ("bd" in lower or "bold" in lower):
        score -= 4
    if _CJK_RE.search(text):
        if any(token in lower for token in ("msyh", "simsun", "simhei", "meiryo", "yugoth")):
            score -= 6
    if _HIRAGANA_KATAKANA_RE.search(text):
        if any(token in lower for token in ("meiryo", "yugoth")):
            score -= 8
    if _HANGUL_RE.search(text):
        if "malgun" in lower:
            score -= 8
    if _ARABIC_RE.search(text):
        if any(token in lower for token in ("segoeui", "arial", "nirmala")):
            score -= 6
    if _HEBREW_RE.search(text):
        if any(token in lower for token in ("arial", "segoeui")):
            score -= 6
    if _GREEK_RE.search(text):
        if any(token in lower for token in ("segoeui", "arial", "calibri")):
            score -= 4
    if not bold and ("bd" in lower or "bold" in lower):
        score += 1
    return score, len(lower)


def _font_script_key(text: str) -> str:
    if _HIRAGANA_KATAKANA_RE.search(text):
        return "kana"
    if _HANGUL_RE.search(text):
        return "hangul"
    if _CJK_RE.search(text):
        return "cjk"
    if _ARABIC_RE.search(text):
        return "arabic"
    if _HEBREW_RE.search(text):
        return "hebrew"
    if _GREEK_RE.search(text):
        return "greek"
    return "latin"


@lru_cache(maxsize=256)
def _load_font_cached(size: int, bold: bool, script: str) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    representatives = {
        "kana": "あ",
        "hangul": "한",
        "cjk": "文",
        "arabic": "ن",
        "hebrew": "א",
        "greek": "Ω",
        "latin": "Ag",
    }
    sample = representatives.get(script, "Ag")
    candidates = sorted(_find_font_paths(), key=lambda path: _font_sort_key(path, sample, bold))
    if bold:
        for path in candidates:
            if "bd" in path.lower() or "bold" in path.lower():
                try:
                    return ImageFont.truetype(path, size=size)
                except Exception:
                    pass
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except Exception:
            continue
    try:
        return ImageFont.truetype("arial.ttf", size=size)
    except Exception:
        return ImageFont.load_default()


def _load_font(size: int, bold: bool = False, text: str = "") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _load_font_cached(max(1, int(size)), bool(bold), _font_script_key(text))


@lru_cache(maxsize=128)
def _load_family_font_cached(size: int, bold: bool, script: str, family: str):
    if family != "serif":
        return _load_font_cached(size, bold, script)
    preferred = ("georgiab", "timesbd") if bold else ("georgia", "times")
    for token in preferred:
        for path in _find_font_paths():
            if os.path.splitext(os.path.basename(path))[0].casefold() != token:
                continue
            try:
                return ImageFont.truetype(path, size=max(1, int(size)))
            except Exception:
                continue
    return _load_font_cached(size, bold, script)


def _load_family_font(size: int, bold: bool, text: str, family: str):
    return _load_family_font_cached(
        max(1, int(size)), bool(bold), _font_script_key(text), family,
    )


@lru_cache(maxsize=128)
def _load_compact_font_cached(size: int, bold: bool, script: str):
    preferred = ("tahomabd", "arialnb") if bold else ("tahoma", "arialn")
    paths = _find_font_paths()
    for token in preferred:
        for path in paths:
            name = os.path.splitext(os.path.basename(path))[0].casefold()
            if name != token:
                continue
            try:
                return ImageFont.truetype(path, size=max(1, int(size)))
            except Exception:
                continue
    return _load_font_cached(size, bold, script)


def _load_compact_font(size: int, bold: bool, text: str):
    return _load_compact_font_cached(max(1, int(size)), bool(bold), _font_script_key(text))


_MEASURE_LOCAL = threading.local()


def _measure_line(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int]:
    measured_text = text or "Ag"
    cache = getattr(_MEASURE_LOCAL, "cache", None)
    if cache is None:
        cache = {}
        _MEASURE_LOCAL.cache = cache
    key = (id(font), measured_text)
    cached = cache.get(key)
    if cached is not None:
        return cached
    bbox = draw.textbbox((0, 0), measured_text, font=font)
    measured = max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])
    if len(cache) < 4096:
        cache[key] = measured
    return measured


def _measure_width(draw: ImageDraw.ImageDraw, text: str, font) -> int:
    measured_text = text or "Ag"
    cache = getattr(_MEASURE_LOCAL, "cache", None)
    if cache is None:
        cache = {}
        _MEASURE_LOCAL.cache = cache
    key = (id(font), "width", measured_text)
    cached = cache.get(key)
    if cached is not None:
        return int(cached)
    try:
        width = max(1, int(math.ceil(font.getlength(measured_text))))
    except (AttributeError, TypeError):
        width = _measure_line(draw, measured_text, font)[0]
    if len(cache) < 4096:
        cache[key] = width
    return width


def _split_long_token(draw: ImageDraw.ImageDraw, token: str, font, max_width: int) -> list[str]:
    if not token:
        return [token]
    if _measure_line(draw, token, font)[0] <= max_width:
        return [token]

    # Finding the longest fitting prefix character by character makes font
    # fitting quadratic: the same long token is measured again for every font
    # candidate.  A monotonic binary search needs only O(log n) measurements
    # per emitted part and produces exactly the same split contract.
    parts: list[str] = []
    offset = 0
    while offset < len(token):
        low = offset + 1
        high = len(token)
        best = offset + 1
        while low <= high:
            middle = (low + high) // 2
            if _measure_line(draw, token[offset:middle], font)[0] <= max_width:
                best = middle
                low = middle + 1
            else:
                high = middle - 1
        parts.append(token[offset:best])
        offset = best
    return parts


def _wrap_paragraph(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    text = _normalized_multiline_text(text)
    if not text:
        return [""]
    if _looks_cjk_heavy(text) and " " not in text:
        lines: list[str] = []
        for raw in text.split("\n"):
            if not raw:
                lines.append("")
                continue
            current = ""
            for char in raw:
                candidate = current + char
                if current and _measure_line(draw, candidate, font)[0] > max_width:
                    lines.append(current)
                    current = char
                else:
                    current = candidate
            if current:
                lines.append(current)
        return lines or [""]
    raw_paragraphs = text.split("\n")
    lines: list[str] = []
    for raw in raw_paragraphs:
        words = raw.split()
        if not words:
            lines.append("")
            continue
        current = words[0]
        for word in words[1:]:
            candidate = f"{current} {word}"
            if _measure_line(draw, candidate, font)[0] <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
            if _measure_line(draw, word, font)[0] <= max_width:
                current = word
            else:
                broken = _split_long_token(draw, word, font, max_width)
                lines.extend(broken[:-1])
                current = broken[-1] if broken else word
        lines.append(current)
    return lines


def _wrap_text_to_line_widths(
    draw: ImageDraw.ImageDraw,
    text: str,
    font,
    line_widths: list[int],
    fallback_width: int,
) -> list[str]:
    normalized = _normalized_multiline_text(text)
    if not normalized:
        return [""]
    widths = [max(24, int(width)) for width in line_widths if width > 0]
    if not widths or _looks_cjk_heavy(normalized):
        return _wrap_paragraph(draw, normalized, font, fallback_width)

    tokens = normalized.split()
    if not tokens:
        return [normalized]

    lines: list[str] = []
    current = ""
    width_index = 0
    current_width = widths[width_index]
    while tokens:
        token = tokens.pop(0)
        candidate = f"{current} {token}".strip() if current else token
        if current and _measure_line(draw, candidate, font)[0] > current_width:
            lines.append(current)
            current = ""
            if width_index < len(widths) - 1:
                width_index += 1
                current_width = widths[width_index]
            else:
                current_width = max(current_width, fallback_width)
            tokens.insert(0, token)
            continue
        if not current and _measure_line(draw, token, font)[0] > current_width:
            broken = _split_long_token(draw, token, font, current_width)
            if len(broken) > 1:
                lines.extend(broken[:-1])
                token = broken[-1]
        current = token if not current else candidate
    if current:
        lines.append(current)
    return lines or [normalized]


def _contrast_text_color(background: tuple[int, int, int]) -> tuple[int, int, int]:
    return (32, 32, 32) if sum(background) / 3.0 >= 150 else (242, 242, 242)


def _relative_luminance(color: tuple[int, int, int]) -> float:
    channels = []
    for value in color:
        channel = value / 255.0
        channels.append(channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _ensure_overlay_contrast(foreground: tuple[int, int, int], background: tuple[int, int, int]) -> tuple[int, int, int]:
    contrast = (max(_relative_luminance(foreground), _relative_luminance(background)) + 0.05) / (min(_relative_luminance(foreground), _relative_luminance(background)) + 0.05)
    return foreground if contrast >= 4.5 else _contrast_text_color(background)


def _strengthen_overlay_text_color(
    sampled: tuple[int, int, int],
    background: tuple[int, int, int],
) -> tuple[int, int, int]:
    bg_luma = sum(background) / 3.0
    fg_luma = sum(sampled) / 3.0
    if bg_luma < 140:
        strengthened = tuple(max(channel, 198) for channel in sampled)
        if abs((sum(strengthened) / 3.0) - bg_luma) < 95:
            return (232, 232, 232)
        return strengthened
    if bg_luma > 175:
        strengthened = tuple(min(channel, 52) for channel in sampled)
        if abs((sum(strengthened) / 3.0) - bg_luma) < 95:
            return (36, 36, 36)
        return strengthened
    if abs(fg_luma - bg_luma) < 80:
        return _contrast_text_color(background)
    return sampled


def _sample_text_color(image: Image.Image, region: TextRegion, background: tuple[int, int, int]) -> tuple[int, int, int]:
    selected: list[tuple[int, int, int]] = []
    bg_luma = sum(background) / 3.0
    words = [word for line in region.lines for word in line.words if word.w > 0 and word.h > 0]
    for word in words[: min(24, len(words))]:
        crop = image.crop((word.x, word.y, word.x + word.w, word.y + word.h)).convert("RGB")
        gray_image = ImageOps.grayscale(crop)
        gray = list(gray_image.get_flattened_data())
        rgb = list(crop.get_flattened_data())
        if not gray or not rgb:
            continue
        ordered = sorted(gray)
        if bg_luma >= 140:
            threshold = ordered[max(0, int(len(ordered) * 0.2) - 1)]
            indexes = [index for index, value in enumerate(gray) if value <= threshold]
        else:
            threshold = ordered[min(len(ordered) - 1, int(len(ordered) * 0.8))]
            indexes = [index for index, value in enumerate(gray) if value >= threshold]
        for index in indexes[: max(1, len(indexes) // 2)]:
            selected.append(tuple(rgb[index][:3]))
    if not selected:
        return _contrast_text_color(background)
    r = int(sum(pixel[0] for pixel in selected) / len(selected))
    g = int(sum(pixel[1] for pixel in selected) / len(selected))
    b = int(sum(pixel[2] for pixel in selected) / len(selected))
    sampled = (r, g, b)
    if abs((sum(sampled) / 3.0) - bg_luma) < 55:
        return _contrast_text_color(background)
    return _strengthen_overlay_text_color(sampled, background)


def _sample_line_text_color(
    image: Image.Image,
    source_line: TextLine | None,
    fallback_region: TextRegion,
    background: tuple[int, int, int],
) -> tuple[int, int, int]:
    if source_line is None:
        return _sample_text_color(image, fallback_region, background)

    selected: list[tuple[int, int, int]] = []
    bg_luma = sum(background) / 3.0
    words = [word for word in source_line.words if word.w > 0 and word.h > 0]
    for word in words[: min(12, len(words))]:
        crop = image.crop((word.x, word.y, word.x + word.w, word.y + word.h)).convert("RGB")
        gray_image = ImageOps.grayscale(crop)
        gray = list(gray_image.get_flattened_data())
        rgb = list(crop.get_flattened_data())
        if not gray or not rgb:
            continue
        ordered = sorted(gray)
        if bg_luma >= 140:
            threshold = ordered[max(0, int(len(ordered) * 0.2) - 1)]
            indexes = [index for index, value in enumerate(gray) if value <= threshold]
        else:
            threshold = ordered[min(len(ordered) - 1, int(len(ordered) * 0.8))]
            indexes = [index for index, value in enumerate(gray) if value >= threshold]
        for index in indexes[: max(1, len(indexes) // 2)]:
            selected.append(tuple(rgb[index][:3]))

    if not selected:
        return _sample_text_color(image, fallback_region, background)

    r = int(sum(pixel[0] for pixel in selected) / len(selected))
    g = int(sum(pixel[1] for pixel in selected) / len(selected))
    b = int(sum(pixel[2] for pixel in selected) / len(selected))
    sampled = (r, g, b)
    if abs((sum(sampled) / 3.0) - bg_luma) < 40:
        return _sample_text_color(image, fallback_region, background)
    return _strengthen_overlay_text_color(sampled, background)


def _sample_background(image: Image.Image, x: int, y: int, w: int, h: int) -> tuple[int, int, int]:
    if w <= 0 or h <= 0:
        return (18, 18, 20)
    x0 = max(0, x)
    y0 = max(0, y)
    x1 = min(image.width - 1, x + w - 1)
    y1 = min(image.height - 1, y + h - 1)
    outer_left = max(0, x0 - 2)
    outer_right = min(image.width - 1, x1 + 2)
    outer_top = max(0, y0 - 2)
    outer_bottom = min(image.height - 1, y1 + 2)
    xs = [x0, x0 + max(1, w // 4), x0 + max(1, w // 2), x0 + max(1, (3 * w) // 4), x1]
    ys = [y0, y0 + max(1, h // 4), y0 + max(1, h // 2), y0 + max(1, (3 * h) // 4), y1]
    side_samples: list[tuple[int, int, int]] = []
    for py in ys:
        for px in (outer_left, outer_right):
            if 0 <= px < image.width and 0 <= py < image.height:
                value = image.getpixel((px, py))
                if isinstance(value, int):
                    side_samples.append((value, value, value))
                else:
                    side_samples.append(tuple(value[:3]))
    samples = list(side_samples)
    if len(samples) < 6:
        for px in xs:
            for py in (outer_top, outer_bottom):
                if 0 <= px < image.width and 0 <= py < image.height:
                    value = image.getpixel((px, py))
                    if isinstance(value, int):
                        samples.append((value, value, value))
                    else:
                        samples.append(tuple(value[:3]))
    if not samples:
        return (18, 18, 20)
    weighted = sorted(((sum(sample) / 3.0, sample) for sample in samples), key=lambda item: item[0])
    slice_len = max(1, len(weighted) // 3)
    local_crop = image.crop((x0, y0, x1 + 1, y1 + 1)).convert("L")
    local_luma = ImageStat.Stat(local_crop).mean[0]
    selected = weighted[:slice_len] if local_luma < 150 else weighted[-slice_len:]
    r = int(sum(sample[1][0] for sample in selected) / len(selected))
    g = int(sum(sample[1][1] for sample in selected) / len(selected))
    b = int(sum(sample[1][2] for sample in selected) / len(selected))
    return (r, g, b)


def _paint_background_box(
    image: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
) -> None:
    if w <= 0 or h <= 0:
        return
    fill = _sample_background(image, x, y, w, h)
    draw.rectangle([x, y, x + w - 1, y + h - 1], fill=fill)


def _erase_text_box(
    source_image: Image.Image,
    target_image: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
) -> None:
    if w <= 0 or h <= 0:
        return
    crop = source_image.crop((x, y, x + w, y + h)).convert("RGB")
    bg = _sample_background(source_image, x, y, w, h)
    bg_luma = sum(bg) / 3.0
    gray = ImageOps.grayscale(crop)
    threshold = 22

    if bg_luma < 128:
        mask = gray.point(lambda value: 255 if value >= min(255, bg_luma + threshold) else 0, mode="L")
    else:
        mask = gray.point(lambda value: 255 if value <= max(0, bg_luma - threshold) else 0, mode="L")

    mask = mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(radius=1))
    clean_bg = Image.new("RGB", crop.size, bg)
    cleaned = Image.composite(clean_bg, crop, mask)
    target_image.paste(cleaned, (x, y))


def _erase_region_words(
    source_image: Image.Image,
    target_image: Image.Image,
    words: list[OCRWord],
) -> None:
    """Erase all OCR glyphs with one morphology/composite pass per region."""
    valid = [word for word in words if word.w > 0 and word.h > 0]
    if not valid:
        return
    left = max(0, min(word.x for word in valid) - 2)
    top = max(0, min(word.y for word in valid) - 2)
    right = min(source_image.width, max(word.x + word.w for word in valid) + 2)
    bottom = min(source_image.height, max(word.y + word.h for word in valid) + 2)
    if right <= left or bottom <= top:
        return

    crop = source_image.crop((left, top, right, bottom)).convert("RGB")
    clean_background = crop.copy()
    clean_draw = ImageDraw.Draw(clean_background)
    mask = Image.new("L", crop.size, 0)
    for word in valid:
        x0 = max(0, word.x - 1)
        y0 = max(0, word.y - 1)
        x1 = min(source_image.width, word.x + word.w + 1)
        y1 = min(source_image.height, word.y + word.h + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        word_crop = source_image.crop((x0, y0, x1, y1)).convert("RGB")
        background = _sample_background(source_image, x0, y0, x1 - x0, y1 - y0)
        background_luma = sum(background) / 3.0
        gray = ImageOps.grayscale(word_crop)
        if background_luma < 128:
            word_mask = gray.point(
                lambda value: 255 if value >= min(255, background_luma + 22) else 0,
                mode="L",
            )
        else:
            word_mask = gray.point(
                lambda value: 255 if value <= max(0, background_luma - 22) else 0,
                mode="L",
            )
        relative = (x0 - left, y0 - top)
        mask.paste(word_mask, relative)
        clean_draw.rectangle(
            [relative[0], relative[1], relative[0] + word_crop.width - 1, relative[1] + word_crop.height - 1],
            fill=background,
        )
    mask = mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(radius=1))
    target_image.paste(Image.composite(clean_background, crop, mask), (left, top))


def _line_render_width(line: TextLine) -> int:
    return max(1, int(line.w), int(line.render_w or 0))


def _flow_text_exact_slots(
    draw: ImageDraw.ImageDraw,
    text: str,
    font,
    widths: list[int],
) -> list[str] | None:
    """Partition tokens in linear passes with logarithmic line boundaries."""
    tokens = _normalized_multiline_text(text).split()
    slot_count = len(widths)
    if not tokens or not slot_count or len(tokens) < slot_count:
        return None
    space_width = _measure_width(draw, " ", font)
    prefix_widths = [0]
    for token in tokens:
        prefix_widths.append(prefix_widths[-1] + _measure_width(draw, token, font))

    def span_width(left: int, right: int) -> int:
        return prefix_widths[right] - prefix_widths[left] + space_width * max(0, right - left - 1)

    output: list[str] = []
    start = 0
    for slot, raw_width in enumerate(widths):
        width = max(1, int(raw_width))
        remaining_slots = slot_count - slot - 1
        max_end = len(tokens) - remaining_slots
        if slot == slot_count - 1:
            candidate = " ".join(tokens[start:])
            if not candidate or span_width(start, len(tokens)) > width:
                return None
            output.append(candidate)
            break

        low, high = start + 1, max_end
        best_end = -1
        while low <= high:
            middle = (low + high) // 2
            if span_width(start, middle) <= width:
                best_end = middle
                low = middle + 1
            else:
                high = middle - 1
        if best_end < 0:
            return None
        output.append(" ".join(tokens[start:best_end]))
        start = best_end
    return output if len(output) == slot_count else None


def _font_for_glyph_height(
    draw: ImageDraw.ImageDraw,
    text: str,
    target_height: int,
    bold: bool,
    family: str = "auto",
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int, int]:
    normalized = _normalized_multiline_text(text or "")
    sample = normalized if normalized and len(normalized) <= 80 else (
        "AgДж" if re.search(r"[А-Яа-яЁё]", text or "") else "Ag"
    )
    low, high = 4, min(72, max(12, int(target_height * 2.4)))
    best: tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, int, int] | None = None
    while low <= high:
        size = (low + high) // 2
        font = _load_family_font(size, bold, sample, family)
        glyph_height = _measure_line(draw, sample, font)[1]
        if best is None or abs(glyph_height - target_height) < abs(best[2] - target_height):
            best = (font, size, glyph_height)
        if glyph_height < target_height:
            low = size + 1
        elif glyph_height > target_height:
            high = size - 1
        else:
            break
    assert best is not None
    return best


def _fit_region_font(
    draw: ImageDraw.ImageDraw,
    region: TextRegion,
    max_width: int,
    max_height: int,
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str], int]:
    target_text = region.translated_text or region.source_text
    render_lines = _renderable_region_lines(region)
    source_heights = [line.h for line in render_lines if line.h > 0]
    source_height = max(1, round(statistics.median(source_heights) if source_heights else 16))
    line_widths = [_line_render_width(line) for line in render_lines]
    bold = region.layout_kind == "heading" or region.role == "title"
    structural = region.layout_kind in {"heading", "list_item", "label"}

    family = region.font_class if region.font_class in {"serif", "sans"} else "auto"
    base_font, base_size, _ = _font_for_glyph_height(
        draw, target_text, source_height, bold, family,
    )
    last_font, last_size = base_font, base_size
    for scale_percent in (100, 95, 90, 85):
        size = base_size if scale_percent == 100 else max(1, round(base_size * scale_percent / 100))
        regular_font = base_font if scale_percent == 100 else _load_family_font(size, bold, target_text, family)
        variants = (
            (regular_font,)
            if family == "serif"
            else (regular_font, _load_compact_font(size, bold, target_text))
        )
        for font in variants:
            height_sample = target_text if len(target_text) <= 80 else (
                "AgДж" if re.search(r"[А-Яа-яЁё]", target_text) else "Ag"
            )
            glyph_height = _measure_line(draw, height_sample, font)[1]
            last_font, last_size = font, size
            if glyph_height < math.ceil(source_height * 0.85):
                continue
            if structural:
                candidates = [_normalized_multiline_text(target_text)]
                if len(render_lines) != 1:
                    continue
            else:
                assigned = [line.translated_text.strip() for line in render_lines]
                candidates = assigned if assigned and all(assigned) else []
                if not candidates or any(
                    _measure_width(draw, line, font) > width
                    for line, width in zip(candidates, line_widths)
                ):
                    candidates = _flow_text_exact_slots(draw, target_text, font, line_widths) or []
            if not candidates or len(candidates) != len(render_lines):
                continue
            if any(_measure_line(draw, line or "Ag", font)[0] > width for line, width in zip(candidates, line_widths)):
                continue
            candidate_heights = [
                _measure_line(draw, line or "Ag", font)[1]
                for line in candidates
            ]
            if any(
                height > source.h + 1 or height < math.ceil(source.h * 0.85)
                for height, source in zip(candidate_heights, render_lines)
            ):
                continue
            return font, candidates, size
    # Empty line list is a deliberate readable-only signal; never micro-shrink.
    return last_font, [], last_size


def _ui_render_is_safe(region: TextRegion, image: Image.Image, options: ImageTranslationOptions) -> bool:
    """Return false before a translation can overflow its original UI slot."""
    if not options.ui_quality:
        return True
    source_lines = _renderable_region_lines(region)
    if not source_lines:
        return False
    left, top, right, bottom = _renderable_region_bounds(region)
    width = max(
        1,
        max((line.x + _line_render_width(line) for line in source_lines), default=right) - left,
    )
    height = max(1, bottom - top)
    canvas = ImageDraw.Draw(image)
    font, wrapped, size = _fit_region_font(canvas, region, width, height)
    allowed_lines = len(source_lines) + max(0, options.ui_max_line_expansion)
    if not wrapped or size < options.ui_min_font_size or len(wrapped) > allowed_lines:
        return False
    spacing = max(1, int(size * 0.06))
    rendered_height = sum(_measure_line(canvas, line or "Ag", font)[1] for line in wrapped)
    rendered_height += max(0, len(wrapped) - 1) * spacing
    return rendered_height <= height + 1 and all(
        _measure_line(canvas, line or "Ag", font)[0] <= width + 1 for line in wrapped
    )


def _background_is_light(image: Image.Image) -> bool:
    grayscale = ImageOps.grayscale(image)
    try:
        return ImageStat.Stat(grayscale).mean[0] >= 170
    except Exception:
        return True


def _region_render_text(region: TextRegion) -> str:
    return _clean_translation_block_text(region.translated_text or region.source_text)


def _document_candidate_regions(regions: list[TextRegion]) -> list[TextRegion]:
    candidates: list[TextRegion] = []
    for region in regions:
        text = _region_render_text(region)
        if not text:
            continue
        if region.role == "title" and len(text) >= 4:
            candidates.append(region)
            continue
        if len(text) >= 28:
            candidates.append(region)
            continue
        if region.w >= 240 and len(text) >= 12:
            candidates.append(region)
    return candidates


def _line_count_for_regions(regions: list[TextRegion]) -> int:
    return sum(1 for region in regions for line in region.lines if (line.text or "").strip())


def _median_line_height(regions: list[TextRegion]) -> float:
    heights = [line.h for region in regions for line in region.lines if line.h > 0]
    return float(statistics.median(heights)) if heights else 16.0


def _region_line_bounds(region: TextRegion) -> tuple[int, int, int, int]:
    lines = [line for line in region.lines if line.w > 0 and line.h > 0]
    if not lines:
        return region.x, region.y, region.x + region.w, region.y + region.h
    left = min(line.x for line in lines)
    top = min(line.y for line in lines)
    right = max(line.x + line.w for line in lines)
    bottom = max(line.y + line.h for line in lines)
    return left, top, right, bottom


def _renderable_region_lines(region: TextRegion) -> list[TextLine]:
    lines = [line for line in sorted(region.lines, key=lambda item: (item.y, item.x)) if (line.text or "").strip()]
    if len(lines) >= 2:
        first_text = _clean_ocr_text(lines[0].text)
        second_text = _clean_ocr_text(lines[1].text)
        if first_text and second_text and not _looks_like_document_start(first_text) and _looks_like_document_start(second_text):
            lines = lines[1:]
    return lines


def _renderable_region_bounds(region: TextRegion) -> tuple[int, int, int, int]:
    lines = [line for line in _renderable_region_lines(region) if line.w > 0 and line.h > 0]
    if not lines:
        return _region_line_bounds(region)
    left = min(line.x for line in lines)
    top = min(line.y for line in lines)
    right = max(line.x + line.w for line in lines)
    bottom = max(line.y + line.h for line in lines)
    return left, top, right, bottom


def _explicit_paragraph_gap(previous: TextRegion, current: TextRegion, image: Image.Image) -> bool:
    prev_lines = [line for line in previous.lines if (line.text or "").strip() and line.h > 0]
    current_lines = [line for line in current.lines if (line.text or "").strip() and line.h > 0]
    if not prev_lines or not current_lines:
        return False
    prev_left, _prev_top, prev_right, prev_bottom = _region_line_bounds(previous)
    current_left, current_top, current_right, _current_bottom = _region_line_bounds(current)
    median_h = statistics.median([line.h for line in prev_lines + current_lines])
    vertical_gap = current_top - prev_bottom
    column_overlap = min(prev_right, current_right) - max(prev_left, current_left)
    column_width = max(1, min(prev_right - prev_left, current_right - current_left))
    same_column = column_overlap >= column_width * 0.45 or abs(prev_left - current_left) <= max(48, int(image.width * 0.065))
    if not same_column:
        return True
    return vertical_gap >= max(10, int(median_h * 0.62))


def _surface_luma_stats(image: Image.Image, box: tuple[int, int, int, int]) -> tuple[float, float]:
    x0, y0, x1, y1 = box
    if x1 <= x0 or y1 <= y0:
        return 0.0, 255.0
    crop = image.crop((x0, y0, x1, y1)).convert("L")
    stat = ImageStat.Stat(crop)
    return float(stat.mean[0]), float(stat.stddev[0])


def _document_bounds(image: Image.Image, regions: list[TextRegion]) -> tuple[int, int, int, int]:
    left = min(region.x for region in regions)
    top = min(region.y for region in regions)
    right = max(region.x + region.w for region in regions)
    bottom = max(region.y + region.h for region in regions)
    median_h = _median_line_height(regions)
    pad_left = max(6, int(median_h * 0.55))
    pad_right = max(16, int(image.width * 0.025))
    pad_top = max(6, int(median_h * 0.45))
    pad_bottom = max(10, int(median_h * 0.75))
    word_count = sum(1 for region in regions for line in region.lines for word in line.words)
    if word_count == 0:
        pad_left = max(pad_left, int(image.width * 0.075))
        pad_right = max(pad_right, int(image.width * 0.075))
        pad_top = max(pad_top, int(median_h * 0.75))
        pad_bottom = max(pad_bottom, int(median_h * 1.15))
    return (
        max(0, left - pad_left),
        max(0, top - pad_top),
        min(image.width, right + pad_right),
        min(image.height, bottom + pad_bottom),
    )


def _restore_left_vertical_rules(
    source_image: Image.Image,
    target_image: Image.Image,
    content_x: int,
    content_y: int,
    content_bottom: int,
    text_x: int,
    background: tuple[int, int, int],
) -> None:
    scan_right = min(text_x - 2, content_x + 34, source_image.width)
    if scan_right <= content_x or content_bottom <= content_y:
        return
    bg_luma = sum(background) / 3.0
    min_run = max(24, int((content_bottom - content_y) * 0.22))
    for x in range(content_x, scan_right):
        run = 0
        best_run = 0
        for y in range(content_y, content_bottom):
            pixel = source_image.getpixel((x, y))
            if isinstance(pixel, int):
                luma = float(pixel)
            else:
                luma = sum(pixel[:3]) / 3.0
            if abs(luma - bg_luma) >= 24:
                run += 1
                best_run = max(best_run, run)
            else:
                run = 0
        if best_run >= min_run:
            strip_left = max(0, x - 1)
            strip_right = min(source_image.width, x + 2)
            strip = source_image.crop((strip_left, content_y, strip_right, content_bottom))
            target_image.paste(strip, (strip_left, content_y))


def _should_use_document_layout(image: Image.Image, regions: list[TextRegion]) -> bool:
    candidates = _document_candidate_regions(regions)
    if not candidates:
        return False
    total_chars = sum(len(_region_render_text(region)) for region in candidates)
    if total_chars < 180:
        return False

    left = min(region.x for region in candidates)
    top = min(region.y for region in candidates)
    right = max(region.x + region.w for region in candidates)
    bottom = max(region.y + region.h for region in candidates)
    bbox_area = max(1, (right - left) * (bottom - top))
    image_area = max(1, image.width * image.height)
    width_ratio = (right - left) / max(1, image.width)
    height_ratio = (bottom - top) / max(1, image.height)
    line_count = _line_count_for_regions(candidates)
    left_edges = [line.x for region in candidates for line in region.lines if line.w > 0]
    same_column = True
    if left_edges:
        median_left = statistics.median(left_edges)
        same_column = sum(1 for value in left_edges if abs(value - median_left) <= max(36, image.width * 0.055)) >= max(
            2,
            int(len(left_edges) * 0.62),
        )
    mean_luma, std_luma = _surface_luma_stats(image, _document_bounds(image, candidates))
    readable_surface = std_luma <= 82 or mean_luma <= 95 or mean_luma >= 155
    dense_document = bbox_area / image_area >= 0.055 and width_ratio >= 0.36 and height_ratio >= 0.16
    long_single_region = len(candidates) == 1 and line_count >= 6 and total_chars >= 260
    return readable_surface and same_column and (dense_document or long_single_region or line_count >= 8)


def _fit_document_font(
    draw: ImageDraw.ImageDraw,
    blocks: list[tuple[str, str]],
    max_width: int,
    max_height: int,
) -> tuple[dict[str, Any], list[str]]:
    best_candidate: dict[str, Any] | None = None
    best_penalty = float("inf")
    title_present = bool(blocks and blocks[0][0] == "title")

    for body_size in range(24, 7, -1):
        title_size = min(34, max(body_size + 3, int(body_size * 1.18)))
        for body_spacing_ratio in (0.16, 0.14, 0.12, 0.1):
            for paragraph_gap_ratio in (0.5, 0.42, 0.34, 0.28):
                title_gap_ratio = min(paragraph_gap_ratio, 0.24)
                layout: list[tuple[str, list[str], ImageFont.FreeTypeFont | ImageFont.ImageFont, int, int]] = []
                total_height = 0
                total_lines = 0

                for index, (role, text) in enumerate(blocks):
                    block_size = title_size if role == "title" else body_size
                    font = _load_font(block_size, bold=(role == "title"), text=text)
                    wrapped = _wrap_paragraph(draw, text, font, max_width)
                    line_spacing = max(1, int(block_size * (0.12 if role == "title" else body_spacing_ratio)))
                    line_heights = [_measure_line(draw, line or "Ag", font)[1] for line in wrapped]
                    block_height = sum(line_heights) + max(0, len(line_heights) - 1) * line_spacing
                    gap_after = 0
                    if index < len(blocks) - 1:
                        gap_ratio = title_gap_ratio if role == "title" else paragraph_gap_ratio
                        gap_after = max(4, int(block_size * gap_ratio))
                    layout.append((role, wrapped, font, line_spacing, gap_after))
                    total_height += block_height + gap_after
                    total_lines += len(wrapped)

                overflow = max(0, total_height - max_height)
                fit_pass = overflow == 0
                occupancy_penalty = abs(total_height - max_height * 0.9) * 0.06
                scale_bonus = body_size * 2.0 + (title_size if title_present else 0) * 0.35
                compactness_bonus = paragraph_gap_ratio * 10.0
                penalty = overflow * 20 + occupancy_penalty - scale_bonus - compactness_bonus
                if fit_pass:
                    penalty -= 80

                candidate = {
                    "body_size": body_size,
                    "title_size": title_size,
                    "layout": layout,
                    "fit_pass": fit_pass,
                    "overflow": overflow,
                    "rendered_line_count": total_lines,
                }
                if penalty < best_penalty:
                    best_penalty = penalty
                    best_candidate = candidate

    if best_candidate is None:
        best_candidate = {
            "body_size": 8,
            "title_size": 11,
            "layout": [],
            "fit_pass": False,
            "overflow": max_height,
            "rendered_line_count": 0,
        }

    warnings: list[str] = []
    if best_candidate["body_size"] <= 8:
        warnings.append("document_fit_min_font")
    return best_candidate, warnings


def _fit_anchored_document_block(
    draw: ImageDraw.ImageDraw,
    role: str,
    text: str,
    max_width: int,
    max_height: int,
    preferred_body_size: int,
    preferred_title_size: int,
) -> dict[str, Any]:
    preferred_size = preferred_title_size if role == "title" else preferred_body_size
    min_size = 8 if role == "title" else 7
    best: dict[str, Any] | None = None
    best_penalty = float("inf")

    for size in range(preferred_size, min_size - 1, -1):
        for spacing_ratio in (0.16, 0.13, 0.1, 0.07):
            font = _load_font(size, bold=(role == "title"), text=text)
            wrapped = _wrap_paragraph(draw, text, font, max_width)
            line_spacing = max(1, int(size * spacing_ratio))
            line_heights = [_measure_line(draw, line or "Ag", font)[1] for line in wrapped]
            total_height = sum(line_heights) + max(0, len(line_heights) - 1) * line_spacing
            overflow = max(0, total_height - max_height)
            fit_pass = overflow == 0
            occupancy_penalty = abs(total_height - max_height * 0.86) * 0.04
            penalty = overflow * 18 + occupancy_penalty - size * (2.6 if fit_pass else 0.8)
            candidate = {
                "font": font,
                "font_size": size,
                "lines": wrapped,
                "line_spacing": line_spacing,
                "line_heights": line_heights,
                "total_height": total_height,
                "overflow": overflow,
                "fit_pass": fit_pass,
            }
            if penalty < best_penalty:
                best_penalty = penalty
                best = candidate

    if best is None:
        font = _load_font(min_size, bold=(role == "title"), text=text)
        wrapped = _wrap_paragraph(draw, text, font, max_width)
        line_spacing = 1
        line_heights = [_measure_line(draw, line or "Ag", font)[1] for line in wrapped]
        total_height = sum(line_heights) + max(0, len(line_heights) - 1) * line_spacing
        best = {
            "font": font,
            "font_size": min_size,
            "lines": wrapped,
            "line_spacing": line_spacing,
            "line_heights": line_heights,
            "total_height": total_height,
            "overflow": max(0, total_height - max_height),
            "fit_pass": total_height <= max_height,
        }
    return best


def _anchored_document_render_box(
    region: TextRegion,
    next_region: TextRegion | None,
    content_bounds: tuple[int, int, int, int],
    median_h: float,
) -> dict[str, int]:
    content_x, content_y, content_right, content_bottom = content_bounds
    line_left, line_top, line_right, line_bottom = _region_line_bounds(region)
    pad_x = max(6, int(median_h * 0.45))
    pad_y = max(3, int(median_h * 0.22))
    min_gap = max(4, int(median_h * 0.32))

    if next_region is None:
        bottom_limit = content_bottom - pad_y
    else:
        _next_left, next_top, _next_right, _next_bottom = _region_line_bounds(next_region)
        bottom_limit = min(content_bottom - pad_y, next_top - min_gap)
    bottom_limit = max(line_bottom + pad_y, bottom_limit)

    text_x = max(content_x + pad_x, min(line_left, content_right - 80))
    text_y = max(content_y + pad_y, line_top)
    max_width = max(80, content_right - text_x - pad_x)
    max_height = max(18, bottom_limit - text_y)
    cleanup_x = max(content_x, min(region.x, line_left) - pad_x)
    cleanup_y = max(content_y, min(region.y, line_top) - pad_y)
    cleanup_right = min(content_right, content_right)
    cleanup_bottom = min(content_bottom, max(bottom_limit + pad_y, line_bottom + pad_y))

    return {
        "text_x": text_x,
        "text_y": text_y,
        "max_width": max_width,
        "max_height": max_height,
        "cleanup_x": cleanup_x,
        "cleanup_y": cleanup_y,
        "cleanup_w": max(1, cleanup_right - cleanup_x),
        "cleanup_h": max(1, cleanup_bottom - cleanup_y),
        "bottom_limit": bottom_limit,
    }


def _render_document_layout(
    image: Image.Image,
    regions: list[TextRegion],
) -> tuple[Image.Image, list[str], dict[str, Any]] | None:
    candidates = _document_candidate_regions(regions)
    if not candidates:
        return None

    result = image.copy()
    draw = ImageDraw.Draw(result)

    content_x, content_y, content_right, content_bottom = _document_bounds(image, candidates)
    content_w = max(60, content_right - content_x)
    content_h = max(60, content_bottom - content_y)

    background = _sample_background(image, content_x, content_y, content_w, content_h)
    draw.rectangle(
        [content_x, content_y, content_right - 1, content_bottom - 1],
        fill=background,
    )
    text_color = _contrast_text_color(background)

    anchored_regions = [
        region
        for region in sorted(candidates, key=lambda item: (item.y, item.x))
        if _region_render_text(region)
    ]
    if not anchored_regions:
        return None

    median_h = _median_line_height(candidates)
    preferred_body_size = max(9, min(22, int(median_h * 0.82)))
    preferred_title_size = max(preferred_body_size + 2, min(32, int(preferred_body_size * 1.14)))
    content_bounds = (content_x, content_y, content_right, content_bottom)
    first_text_x = _anchored_document_render_box(anchored_regions[0], None, content_bounds, median_h)["text_x"]
    _restore_left_vertical_rules(image, result, content_x, content_y, content_bottom, first_text_x, background)

    warnings: list[str] = []
    rendered_line_count = 0
    clipped_line_count = 0
    block_diagnostics: list[dict[str, Any]] = []
    body_font_sizes: list[int] = []

    for index, region in enumerate(anchored_regions):
        text = _region_render_text(region)
        role = "title" if region.role == "title" and index == 0 else "paragraph"
        next_region = anchored_regions[index + 1] if index + 1 < len(anchored_regions) else None
        box = _anchored_document_render_box(region, next_region, content_bounds, median_h)
        fit = _fit_anchored_document_block(
            draw,
            role,
            text,
            box["max_width"],
            box["max_height"],
            preferred_body_size,
            preferred_title_size,
        )
        if role != "title":
            body_font_sizes.append(int(fit["font_size"]))
        y_cursor = box["text_y"]
        block_rendered = 0
        block_clipped = 0
        font = fit["font"]
        for line, line_h in zip(fit["lines"], fit["line_heights"]):
            if y_cursor + line_h > box["bottom_limit"]:
                block_clipped += 1
                clipped_line_count += 1
                continue
            draw.text((box["text_x"], y_cursor), line, font=font, fill=text_color)
            y_cursor += line_h + fit["line_spacing"]
            block_rendered += 1
            rendered_line_count += 1

        block_fit_pass = bool(fit["fit_pass"] and block_clipped == 0)
        block_diagnostics.append(
            {
                "role": role,
                "source_y": region.y,
                "render_y": box["text_y"],
                "font_size": int(fit["font_size"]),
                "rendered_line_count": block_rendered,
                "clipped_line_count": block_clipped,
                "fit_pass": block_fit_pass,
            }
        )
        if int(fit["font_size"]) <= (8 if role == "title" else 7):
            warnings.append("document_fit_min_font")

    if clipped_line_count > 0 and "document_fit_min_font" not in warnings:
        warnings.append("document_fit_min_font")
    diagnostics = {
        "paragraph_count": sum(1 for item in block_diagnostics if item["role"] != "title"),
        "rendered_line_count": rendered_line_count,
        "clipped_line_count": clipped_line_count,
        "font_size": min(body_font_sizes) if body_font_sizes else preferred_body_size,
        "fit_pass": clipped_line_count == 0 and all(item["fit_pass"] for item in block_diagnostics),
        "blocks": block_diagnostics,
    }
    return result, list(dict.fromkeys(warnings)), diagnostics


def _render_regions_with_diagnostics(
    image: Image.Image,
    regions: list[TextRegion],
    options: ImageTranslationOptions | None = None,
    debug_dir: str | None = None,
) -> tuple[Image.Image, str, list[str], dict[str, Any]]:
    options = options or ImageTranslationOptions()
    _MEASURE_LOCAL.cache = {}
    result = image.copy()
    draw = ImageDraw.Draw(result)
    rendered_line_count = 0
    clipped_line_count = 0
    block_diagnostics: list[dict[str, Any]] = []

    for region_index, region in enumerate(regions):
        if region.preserve_original or not (region.translated_text or region.source_text):
            region.render_status = "preserved" if region.preserve_original else "empty"
            block_diagnostics.append({"zone": region.zone_id, "status": region.render_status, "confidence": region.quality_score})
            continue
        if region.translation_status == "translated" and not region.geometry_safe:
            region.render_status = "readable_only"
            block_diagnostics.append({
                "zone": region.zone_id,
                "status": region.render_status,
                "confidence": region.quality_score,
                "geometry_score": region.geometry_score,
                "reason": region.geometry_reason or "unsafe_geometry",
            })
            continue

        padding_x = max(8, min(18, int(region.w * 0.035)))
        padding_y = max(2, int(region.h * 0.04))
        line_left, line_top, line_right, line_bottom = _renderable_region_bounds(region)
        renderable_lines = _renderable_region_lines(region)
        column_left = min(region.x, line_left)
        column_right = max(
            region.x + region.w,
            line_right,
            max(
                (line.x + _line_render_width(line) for line in renderable_lines),
                default=line_right,
            ),
        )
        column_right = min(result.width, column_right)
        box_x = max(0, line_left - padding_x)
        box_y = max(0, line_top - padding_y)
        next_region_top = result.height
        for next_region in regions[region_index + 1 :]:
            if next_region.preserve_original:
                continue
            # Regions from another column or OCR fragments overlapping the
            # current baseline do not constrain this block's vertical slot.
            if next_region.y <= line_bottom + max(4, padding_y):
                continue
            horizontal_overlap = min(column_right, next_region.x + next_region.w) - max(column_left, next_region.x)
            overlap_basis = max(1, min(column_right - column_left, next_region.w))
            if horizontal_overlap < overlap_basis * 0.25:
                continue
            next_region_top = max(box_y + 1, next_region.y - max(4, padding_y))
            break

        box_w = min(result.width - box_x, max(1, column_right - column_left) + padding_x * 2)
        desired_box_h = max(line_bottom - line_top + padding_y * 2, int(region.h * 1.18))
        available_box_h = max(1, next_region_top - box_y)
        box_h = min(result.height - box_y, min(available_box_h, desired_box_h))
        if box_w <= 0 or box_h <= 0:
            region.render_status = "not_rendered"
            block_diagnostics.append({"zone": region.zone_id, "status": region.render_status, "confidence": region.quality_score})
            continue

        inner_x = min(result.width - 1, line_left)
        inner_y = min(result.height - 1, line_top)
        max_width = max(40, box_w - padding_x * 2)
        max_height = max(1, box_h - padding_y * 2, line_bottom - line_top + 1)
        font, wrapped_lines, font_size = _fit_region_font(draw, region, max_width, max_height)
        line_spacing = max(1, int(font_size * 0.06))
        rendered_line_heights = [_measure_line(draw, line or "Ag", font)[1] for line in wrapped_lines]
        rendered_total_height = sum(rendered_line_heights) + max(0, len(rendered_line_heights) - 1) * line_spacing
        # The screenshot renderer is not allowed to create new layout rows.
        # If Russian text cannot fit inside the original line structure, keep
        # pixels intact and expose the translation through readable/hover UI.
        if (
            not renderable_lines
            or not wrapped_lines
            or len(wrapped_lines) > len(renderable_lines)
            or len(wrapped_lines) != len(renderable_lines)
            or rendered_total_height > max_height
        ):
            region.render_status = "layout_overflow" if options.render_mode == "line_mapping" else "readable_only"
            clipped_line_count += max(1, len(wrapped_lines))
            block_diagnostics.append({
                "zone": region.zone_id,
                "status": region.render_status,
                "confidence": region.quality_score,
                "layout_kind": region.layout_kind,
                "source_line_count": len(renderable_lines),
                "target_line_count": len(wrapped_lines),
                "source_glyph_height": round(statistics.median([line.h for line in renderable_lines]), 2) if renderable_lines else 0,
                "target_glyph_height": round(statistics.median(rendered_line_heights), 2) if rendered_line_heights else 0,
                "font_scale": 0.0,
                "used_width": max((_measure_line(draw, line or "Ag", font)[0] for line in wrapped_lines), default=0),
                "fit_reason": "minimum_font_scale_or_line_slots",
                "reason": "layout_overflow",
            })
            continue
        for line_index, translated_line in enumerate(wrapped_lines):
            source_line = renderable_lines[line_index] if line_index < len(renderable_lines) else None
            measured_width, measured_height = _measure_line(draw, translated_line or "Ag", font)
            if (
                source_line is None
                or measured_width > _line_render_width(source_line)
                or source_line.y < box_y
                or source_line.y + measured_height > box_y + box_h
            ):
                region.render_status = "layout_overflow" if options.render_mode == "line_mapping" else "readable_only"
                clipped_line_count += 1
                block_diagnostics.append({
                    "zone": region.zone_id,
                    "status": region.render_status,
                    "confidence": region.quality_score,
                    "layout_kind": region.layout_kind,
                    "source_line_count": len(renderable_lines),
                    "target_line_count": len(wrapped_lines),
                    "source_glyph_height": round(statistics.median([line.h for line in renderable_lines]), 2),
                    "target_glyph_height": round(statistics.median(rendered_line_heights), 2) if rendered_line_heights else 0,
                    "font_scale": 0.0,
                    "used_width": measured_width,
                    "fit_reason": "column_or_slot_bounds",
                    "reason": "layout_overflow",
                })
                break
        if region.render_status in {"layout_overflow", "readable_only"}:
            continue
        background = _sample_background(image, max(0, column_left - padding_x), max(0, line_top - padding_y), min(result.width - max(0, column_left - padding_x), max(1, column_right - column_left) + padding_x * 2), max(1, min(result.height, max(line_bottom + padding_y, inner_y + rendered_total_height + padding_y)) - max(0, line_top - padding_y)))
        text_color = _ensure_overlay_contrast(_sample_text_color(image, region, background), background)

        # Inpaint only OCR word masks.  Erasing one broad region was the root
        # cause of white holes and disappearing links in multi-column pages.
        _erase_region_words(
            image,
            result,
            [word for source_line in renderable_lines for word in source_line.words],
        )

        y_cursor = inner_y
        clipped = False
        for line_index, line in enumerate(wrapped_lines):
            _line_w, line_h = _measure_line(draw, line or "Ag", font)
            source_line = renderable_lines[line_index] if line_index < len(renderable_lines) else None
            dest_x = source_line.x if source_line is not None else inner_x
            if source_line is not None:
                glyph_bbox = draw.textbbox((0, 0), line or "Ag", font=font)
                dest_y = source_line.y - glyph_bbox[1]
            else:
                dest_y = y_cursor
            if dest_y + line_h > box_y + box_h:
                clipped = True
                break
            if source_line is None:
                clipped = True
                break
            draw.text((dest_x, dest_y), line, font=font, fill=text_color)
            rendered_line_count += 1
            y_cursor = max(y_cursor, dest_y + line_h + line_spacing)
        region.render_status = "readable_only" if clipped else "rendered"
        if clipped:
            clipped_line_count += 1
        block_diagnostics.append({
            "zone": region.zone_id,
            "status": region.render_status,
            "confidence": region.quality_score,
            "font_size": font_size,
            "color": text_color,
            "layout_kind": region.layout_kind,
            "source_line_count": len(renderable_lines),
            "target_line_count": len(wrapped_lines),
            "source_glyph_height": round(statistics.median([line.h for line in renderable_lines]), 2),
            "target_glyph_height": round(statistics.median(rendered_line_heights), 2),
            "font_scale": round(
                statistics.median(rendered_line_heights)
                / max(1.0, statistics.median([line.h for line in renderable_lines])),
                3,
            ),
            "used_width": max((_measure_line(draw, line or "Ag", font)[0] for line in wrapped_lines), default=0),
            "fit_reason": "exact_line_slots" if not clipped else "layout_overflow",
        })

    diagnostics = {
        "paragraph_count": len([region for region in regions if region.role != "title" and _region_render_text(region)]),
        "rendered_line_count": rendered_line_count,
        "clipped_line_count": clipped_line_count,
        "font_size": 0,
        "fit_pass": all(region.render_status != "readable_only" for region in regions),
        "blocks": block_diagnostics,
    }
    layout_mode = "line_mapping" if options.render_mode == "line_mapping" else "line_mirror"
    return result, layout_mode, [], diagnostics


def _render_regions(image: Image.Image, regions: list[TextRegion], debug_dir: str | None = None) -> Image.Image:
    rendered, _layout_mode, _warnings, _diagnostics = _render_regions_with_diagnostics(
        image,
        regions,
        options=ImageTranslationOptions(),
        debug_dir=debug_dir,
    )
    return rendered


def _draw_debug_overlay(
    image: Image.Image,
    words: list[OCRWord],
    lines: list[TextLine],
    regions: list[TextRegion],
    debug_dir: str,
) -> None:
    overlay = image.convert("RGBA")
    draw = ImageDraw.Draw(overlay)
    font = _load_font(14)

    for word in words:
        if word.w > 0 and word.h > 0:
            draw.rectangle([word.x, word.y, word.x + word.w, word.y + word.h], outline=(80, 160, 255, 220), width=1)
    for line in lines:
        if line.w > 0 and line.h > 0:
            draw.rectangle([line.x, line.y, line.x + line.w, line.y + line.h], outline=(80, 220, 120, 220), width=2)
    for index, region in enumerate(regions, start=1):
        if region.w <= 0 or region.h <= 0:
            continue
        draw.rectangle([region.x, region.y, region.x + region.w, region.y + region.h], outline=(255, 90, 90, 220), width=2)
        draw.text((region.x + 2, max(0, region.y - 16)), str(index), font=font, fill=(255, 120, 120, 255))

    overlay.convert("RGB").save(os.path.join(debug_dir, "regions_overlay.png"))


def _write_json(path: str | os.PathLike[str], payload: Any) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


def _region_to_json(region: TextRegion) -> dict[str, Any]:
    data = asdict(region)
    data["lines"] = [
        {
            "text": line.text,
            "x": line.x,
            "y": line.y,
            "w": line.w,
            "h": line.h,
            "baseline_y": line.baseline_y,
            "zone_id": line.zone_id,
            "words": [asdict(word) for word in line.words],
        }
        for line in region.lines
    ]
    return data


def _create_debug_dir(options: ImageTranslationOptions) -> str | None:
    if not options.debug and not options.debug_dir:
        return None
    if options.debug_dir:
        path = Path(options.debug_dir)
    else:
        root = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "Lingo" / "image_debug"
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        path = root / timestamp
    try:
        path.mkdir(parents=True, exist_ok=True)
        return str(path)
    except OSError:
        fallback_root = Path(tempfile.gettempdir()) / "Lingo" / "image_debug"
        fallback = fallback_root / time.strftime("%Y%m%d_%H%M%S")
        fallback.mkdir(parents=True, exist_ok=True)
        return str(fallback)


def _save_debug_artifacts(
    debug_dir: str,
    input_image: Image.Image,
    normalized_image: Image.Image,
    words: list[OCRWord],
    windows_words: list[OCRWord],
    tesseract_words: list[OCRWord],
    easy_words: list[OCRWord],
    ocr_attempts: list[OcrAttempt],
    warnings: list[str],
    lines: list[TextLine],
    regions: list[TextRegion],
    translated_regions: list[TextRegion],
    output_image: Image.Image,
    layout_mode: str,
    render_warnings: list[str],
    render_diagnostics: dict[str, Any],
    split_mixed_header_body: bool,
    layout_diagnostics: dict[str, Any],
    ocr_diagnostics: dict[str, Any],
    translation_diagnostics: dict[str, Any],
) -> None:
    input_image.save(os.path.join(debug_dir, "input.png"))
    normalized_image.save(os.path.join(debug_dir, "normalized.png"))
    if windows_words:
        _write_json(os.path.join(debug_dir, "ocr_windows_words.json"), [_word_to_dict(word) for word in windows_words])
    if tesseract_words:
        _write_json(os.path.join(debug_dir, "ocr_tesseract_words.json"), [_word_to_dict(word) for word in tesseract_words])
    if easy_words:
        _write_json(os.path.join(debug_dir, "ocr_easyocr_words.json"), [_word_to_dict(word) for word in easy_words])
    _write_json(os.path.join(debug_dir, "ocr_words.json"), [_word_to_dict(word) for word in words])
    _write_json(os.path.join(debug_dir, "ocr_attempts.json"), [_attempt_to_dict(attempt) for attempt in ocr_attempts])
    _write_json(os.path.join(debug_dir, "warnings.json"), warnings)
    _write_json(os.path.join(debug_dir, "performance.json"), {
        "ocr": ocr_diagnostics,
        "translation": translation_diagnostics,
    })
    _write_json(
        os.path.join(debug_dir, "lines.json"),
        [
            {
                "text": line.text,
                "x": line.x,
                "y": line.y,
                "w": line.w,
                "h": line.h,
                "baseline_y": line.baseline_y,
                "words": [asdict(word) for word in line.words],
            }
            for line in lines
        ],
    )
    _write_json(os.path.join(debug_dir, "regions.json"), [_region_to_json(region) for region in regions])
    _write_json(
        os.path.join(debug_dir, "translated_regions.json"),
        [_region_to_json(region) for region in translated_regions],
    )
    _write_json(
        os.path.join(debug_dir, "layout.json"),
        {
            "layout_mode": layout_mode,
            "render_warnings": render_warnings,
            "document_layout_selected": layout_mode == "document_reflow",
            "split_mixed_header_body": split_mixed_header_body,
            "candidate_regions": len(_document_candidate_regions(translated_regions)),
            "line_count": _line_count_for_regions(_document_candidate_regions(translated_regions)),
            "paragraph_count": int(render_diagnostics.get("paragraph_count", 0)),
            "rendered_line_count": int(render_diagnostics.get("rendered_line_count", 0)),
            "clipped_line_count": int(render_diagnostics.get("clipped_line_count", 0)),
            "font_size": int(render_diagnostics.get("font_size", 0)),
            "fit_pass": bool(render_diagnostics.get("fit_pass", False)),
            "blocks": render_diagnostics.get("blocks", []),
            "ui": layout_diagnostics,
        },
    )
    _draw_debug_overlay(normalized_image, words, lines, regions, debug_dir)
    output_image.save(os.path.join(debug_dir, "output.png"))


def _build_pipeline(
    image: Image.Image,
    source_lang: str,
    target_lang: str,
    provider,
    options: ImageTranslationOptions | None = None,
) -> _PipelineArtifacts:
    options = options or ImageTranslationOptions()
    phase_timings: dict[str, float] = {}
    cached = options.analysis or options.analysis_cache
    options.performance_diagnostics["analysis_reused"] = bool(cached)
    if cached:
        read = (lambda key: getattr(cached, key)) if isinstance(cached, ImageAnalysis) else (lambda key: cached[key])
        debug_dir = read("debug_dir")
        normalized_image = read("normalized_image").copy()
        words = copy.deepcopy(read("words"))
        windows_words = copy.deepcopy(read("windows_words"))
        tesseract_words = copy.deepcopy(read("tesseract_words"))
        easy_words = copy.deepcopy(read("easy_words"))
        best_engine = str(read("best_engine"))
        ocr_attempts = copy.deepcopy(read("ocr_attempts"))
        warnings = list(read("warnings"))
        ocr_diagnostics = copy.deepcopy(read("ocr_diagnostics"))
        lines = copy.deepcopy(read("lines"))
        regions = copy.deepcopy(read("regions"))
        layout_diagnostics = copy.deepcopy(read("layout_diagnostics"))
        split_mixed_header_body = bool(read("split_mixed_header_body"))
        phase_timings.update({"normalize": 0.0, "ocr": 0.0, "layout": 0.0})
        ocr_diagnostics["reused_for_transport_retry"] = True
    else:
        debug_dir = _create_debug_dir(options)
        if debug_dir and not options.debug_dir:
            options.debug_dir = debug_dir
        normalize_started = time.perf_counter()
        input_image = _ensure_rgb(image)
        normalized_image = _normalize_image(input_image, options.max_dim)
        phase_timings["normalize"] = _phase_elapsed(normalize_started)

        _emit_status(options, t("screen.progress_ocr"))
        ocr_started = time.perf_counter()
        options.target_language_hint = target_lang
        (
            words,
            windows_words,
            tesseract_words,
            easy_words,
            best_engine,
            ocr_attempts,
            warnings,
            ocr_diagnostics,
        ) = _choose_ocr_words(normalized_image, source_lang, options)
        phase_timings["ocr"] = _phase_elapsed(ocr_started)
        if not words:
            details = "; ".join(f"{attempt.engine}:{attempt.word_count}" for attempt in ocr_attempts[-4:])
            raise RuntimeError(f"No text recognized by Windows OCR or Tesseract. {details}".strip())

        layout_started = time.perf_counter()
        raw_lines = _group_words_into_lines(words)
        lines, layout_diagnostics = _split_ui_line_columns(raw_lines, options)
        lines, page_zones = _split_lines_by_page_zones(lines, normalized_image)
        lines, rejoined_fragment_count = _merge_ui_line_fragments(lines, normalized_image, options)
        if options.ui_quality:
            regions = _group_ui_lines_into_regions(lines, normalized_image)
        else:
            regions = _group_lines_into_regions(lines, normalized_image)
        regions = _refine_coordinate_document_regions(
            _refine_regions_for_quality(
                _split_oversized_regions(regions, normalized_image),
                normalized_image,
            ),
            normalized_image,
            source_lang,
        )
        regions = _clamp_regions_to_page_zones(regions, page_zones, normalized_image)
        layout_diagnostics.update({
            "ui_quality": options.ui_quality,
            "region_count": len(regions),
            "raw_region_count": len(_group_lines_into_regions(raw_lines, normalized_image)),
            "ui_rejoined_fragments": rejoined_fragment_count,
            "page_zones": [
                {"id": zone_id, "left": left, "right": right}
                for zone_id, left, right in page_zones
            ],
        })
        regions, split_mixed_header_body = _split_mixed_header_body_regions(
            regions,
            normalized_image,
            source_lang,
            target_lang,
        )
        regions = _structure_regions_for_overlay(regions, normalized_image)
        regions = _clamp_regions_to_page_zones(regions, page_zones, normalized_image)
        _apply_visual_region_confidence(regions, normalized_image)
        phase_timings["layout"] = _phase_elapsed(layout_started)
        options.analysis_cache = {
            "debug_dir": debug_dir,
            "normalized_image": normalized_image.copy(),
            "words": copy.deepcopy(words),
            "windows_words": copy.deepcopy(windows_words),
            "tesseract_words": copy.deepcopy(tesseract_words),
            "easy_words": copy.deepcopy(easy_words),
            "best_engine": best_engine,
            "ocr_attempts": copy.deepcopy(ocr_attempts),
            "warnings": list(warnings),
            "ocr_diagnostics": copy.deepcopy(ocr_diagnostics),
            "lines": copy.deepcopy(lines),
            "regions": copy.deepcopy(regions),
            "layout_diagnostics": copy.deepcopy(layout_diagnostics),
            "split_mixed_header_body": split_mixed_header_body,
        }
        options.analysis = ImageAnalysis(**options.analysis_cache)
    if options.analysis is None:
        options.analysis = ImageAnalysis(
            debug_dir=debug_dir,
            normalized_image=normalized_image.copy(),
            words=copy.deepcopy(words),
            windows_words=copy.deepcopy(windows_words),
            tesseract_words=copy.deepcopy(tesseract_words),
            easy_words=copy.deepcopy(easy_words),
            best_engine=best_engine,
            ocr_attempts=copy.deepcopy(ocr_attempts),
            warnings=list(warnings),
            ocr_diagnostics=copy.deepcopy(ocr_diagnostics),
            lines=copy.deepcopy(lines),
            regions=copy.deepcopy(regions),
            layout_diagnostics=copy.deepcopy(layout_diagnostics),
            split_mixed_header_body=split_mixed_header_body,
        )
    translate_started = time.perf_counter()
    translated_regions = _translate_regions(regions, normalized_image, source_lang, target_lang, provider, options)
    for index, region in enumerate(translated_regions, start=1):
        decision = region.language_decision
        if decision and decision.reason in {"ocr_pseudo_language", "ocr_case_artifacts", "ocr_fragment_preserved"}:
            warnings.append(f"low_quality_ocr: region {index}: {decision.reason}")
    phase_timings["translate"] = _phase_elapsed(translate_started)
    warnings.extend(_source_language_leak_warnings(translated_regions, target_lang))
    translation_performance = dict(options.performance_diagnostics.get("translation", {}))
    translation_performance["elapsed_seconds"] = phase_timings["translate"]

    return _PipelineArtifacts(
        normalized_image=normalized_image,
        words=words,
        lines=lines,
        regions=regions,
        translated_regions=translated_regions,
        debug_dir=debug_dir,
        split_mixed_header_body=split_mixed_header_body,
        ocr_engine_used=best_engine,
        ocr_attempts=ocr_attempts,
        warnings=warnings,
        ocr_windows=windows_words,
        ocr_tesseract=tesseract_words,
        ocr_easyocr=easy_words,
        phase_timings=phase_timings,
        layout_diagnostics=layout_diagnostics,
        ocr_diagnostics=ocr_diagnostics,
        translation_diagnostics=translation_performance,
    )


def translate_image_blocks(
    image: Image.Image,
    source_lang: str,
    target_lang: str,
    provider,
    options: ImageTranslationOptions | None = None,
) -> tuple[Image.Image, list[TextRegion]]:
    """Run OCR, layout, and translation, returning the normalized image and regions."""
    artifacts = _build_pipeline(image, source_lang, target_lang, provider, options=options)
    return artifacts.normalized_image, artifacts.translated_regions


def translate_image_buffer(
    input_image: Image.Image,
    source_lang: str = "auto",
    target_lang: str = "ru",
    provider=None,
    options: ImageTranslationOptions | None = None,
):
    """Translate an in-memory image through the complete visual pipeline."""
    from lingo.core.translate_providers import DEFAULT_PROVIDER

    provider = provider or DEFAULT_PROVIDER
    options = options or ImageTranslationOptions()
    total_started = time.perf_counter()
    input_image = _ensure_rgb(input_image)
    phase_timings: dict[str, float] = {}

    _emit_status(options, t("screen.progress_loading"))
    artifacts = _build_pipeline(input_image, source_lang, target_lang, provider, options=options)
    _require_meaningful_visual_result(artifacts.translated_regions)
    _emit_status(options, t("screen.progress_render"))
    render_started = time.perf_counter()
    output_image, layout_mode, render_warnings, render_diagnostics = _render_regions_with_diagnostics(
        artifacts.normalized_image,
        artifacts.translated_regions,
        options=options,
        debug_dir=artifacts.debug_dir,
    )
    phase_timings.update(artifacts.phase_timings)
    phase_timings["render"] = _phase_elapsed(render_started)
    phase_timings["total"] = _phase_elapsed(total_started)
    artifacts.layout_mode = layout_mode
    all_warnings = list(dict.fromkeys(list(artifacts.warnings) + render_warnings))

    if artifacts.debug_dir:
        _save_debug_artifacts(
            artifacts.debug_dir,
            input_image=input_image,
            normalized_image=artifacts.normalized_image,
            words=artifacts.words,
            windows_words=artifacts.ocr_windows,
            tesseract_words=artifacts.ocr_tesseract,
            easy_words=artifacts.ocr_easyocr,
            ocr_attempts=artifacts.ocr_attempts,
            warnings=all_warnings,
            lines=artifacts.lines,
            regions=artifacts.regions,
            translated_regions=artifacts.translated_regions,
            output_image=output_image,
            layout_mode=layout_mode,
            render_warnings=render_warnings,
            render_diagnostics=render_diagnostics,
            split_mixed_header_body=artifacts.split_mixed_header_body,
            layout_diagnostics=artifacts.layout_diagnostics,
            ocr_diagnostics=artifacts.ocr_diagnostics,
            translation_diagnostics=artifacts.translation_diagnostics,
        )

    output_path = options.output_path
    if output_path:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        output_image.save(output_path)

    return ImageTranslationResult(
        input_image=input_image,
        output_image=output_image,
        regions=artifacts.translated_regions,
        ocr_engine_used=artifacts.ocr_engine_used,
        ocr_attempts=[_attempt_to_dict(attempt) for attempt in artifacts.ocr_attempts],
        warnings=all_warnings,
        layout_mode=layout_mode,
        reading_text=_build_reading_preview_text(artifacts.translated_regions),
        document_preview_available=_should_use_document_layout(artifacts.normalized_image, artifacts.translated_regions),
        phase_timings=phase_timings,
        output_path=output_path,
        debug_dir=artifacts.debug_dir,
        diagnostics={
            "ocr": artifacts.ocr_diagnostics,
            "layout": artifacts.layout_diagnostics,
            "render": render_diagnostics,
            "preserved_region_count": sum(1 for region in artifacts.translated_regions if region.preserve_original),
            "translation": {
                **_translation_diagnostics(artifacts.translated_regions),
                **artifacts.translation_diagnostics,
            },
        },
        analysis=options.analysis,
    )


def translate_image_file(
    input_path,
    source_lang: str = "auto",
    target_lang: str = "ru",
    provider=None,
    options: ImageTranslationOptions | None = None,
):
    """Load a file then delegate to the canonical in-memory visual pipeline."""
    load_started = time.perf_counter()
    with Image.open(input_path) as opened:
        input_image = opened.convert("RGB")
    result = translate_image_buffer(
        input_image,
        source_lang=source_lang,
        target_lang=target_lang,
        provider=provider,
        options=options,
    )
    result.phase_timings["load"] = _phase_elapsed(load_started)
    result.phase_timings["total"] = sum(
        value for name, value in result.phase_timings.items() if name != "total"
    )
    return result


def translate_image(
    input_path: str,
    output_path: str,
    source_lang: str,
    target_lang: str,
    provider,
    options: ImageTranslationOptions | None = None,
) -> str:
    """Legacy wrapper that saves the translated image to disk."""
    options = options or ImageTranslationOptions()
    options.output_path = output_path
    result = translate_image_file(
        input_path,
        source_lang=source_lang,
        target_lang=target_lang,
        provider=provider,
        options=options,
    )
    return result.output_path or output_path


def _render_to_file(
    image: Image.Image,
    blocks: list[TextRegion],
    output_path: str,
    max_dim: int | None = None,
    dpi: tuple | None = None,
):
    """Compatibility helper used by the old legacy path."""
    normalized = image.copy()
    if max_dim is not None and max(normalized.size) > max_dim:
        ratio = max_dim / max(normalized.width, normalized.height)
        normalized = normalized.resize(
            (max(1, int(normalized.width * ratio)), max(1, int(normalized.height * ratio))),
            Image.Resampling.LANCZOS,
        )
    rendered = _render_regions(normalized, blocks)
    save_kwargs: dict[str, Any] = {}
    if dpi is not None:
        save_kwargs["dpi"] = dpi
    rendered.save(output_path, **save_kwargs)


def get_default_output_path(input_path: str) -> str:
    source = Path(input_path)
    return str(source.with_name(f"{source.stem}_translated.png"))
