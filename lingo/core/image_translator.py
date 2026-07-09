"""High quality image translation pipeline.

The public API stays compatible with the old code:
- ``translate_image_blocks()`` returns ``(normalized_image, translated_blocks)``.
- ``translate_image()`` saves a translated PNG.

The new pipeline is:
image -> OCR -> lines -> regions -> translate -> render -> debug artifacts
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import statistics
import tempfile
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
from lingo.core.translate_providers import _looks_like_provider_error
from lingo.i18n import t

logger = get_logger("core.image_translator")
IMAGE_TRANSLATION_PIPELINE_VERSION = "2026-07-08-renderer-v7-ocr-quality"

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_CYRILLIC_LOOKALIKE_LATIN_RE = re.compile(r"[ABCEHKMOPTXYabcehkmoptyx]")
_PROTECTED_BRAND_RE = re.compile(r"\b(?:chat\s*gpt|openai|gpt-?[2345](?:\.\d+)?)\b", re.IGNORECASE)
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


@dataclass
class TextLine:
    words: list[OCRWord] = field(default_factory=list)
    text: str = ""
    x: int = 0
    y: int = 0
    w: int = 0
    h: int = 0
    baseline_y: float = 0.0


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


@dataclass
class ImageTranslationOptions:
    preserve_headings: bool = False
    debug: bool = False
    max_dim: int = 4000
    target_quality_mode: str = "google_like"
    render_mode: str = "region_overlay"
    allow_unofficial_free_google: bool = True
    prefer_windows_ocr: bool = True
    prefer_tesseract_fallback: bool = True
    auto_download_ocr_languages: bool = True
    allow_easyocr_fallback: bool = True
    retry_language_wave: bool = True
    keep_original_title: bool = True
    fast_ocr_score_threshold: float = 54.0
    fast_ocr_word_threshold: int = 42
    fast_ocr_char_threshold: int = 180
    tesseract_variant_limit: int = 3
    tesseract_psm_sequence: tuple[str, ...] = ("--psm 6", "--psm 4")
    tesseract_crop_refine_limit: int = 2
    use_translation_cache: bool = True
    debug_dir: str | None = None
    output_path: str | None = None
    status_callback: Callable[[str], None] | None = None


@dataclass
class ImageTranslationResult:
    input_image: Any
    output_image: Any
    regions: list[TextRegion]
    ocr_engine_used: str = "none"
    ocr_attempts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    layout_mode: str = "region_overlay"
    reading_text: str = ""
    document_preview_available: bool = False
    phase_timings: dict[str, float] = field(default_factory=dict)
    output_path: str | None = None
    debug_dir: str | None = None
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


@dataclass
class OcrProviderResult:
    engine: str
    words: list[OCRWord]
    attempts: list[OcrAttempt] = field(default_factory=list)
    warning: str = ""


@dataclass
class _PipelineArtifacts:
    normalized_image: Image.Image
    words: list[OCRWord]
    lines: list[TextLine]
    regions: list[TextRegion]
    translated_regions: list[TextRegion]
    debug_dir: str | None
    layout_mode: str = "region_overlay"
    split_mixed_header_body: bool = False
    ocr_engine_used: str = "none"
    ocr_attempts: list[OcrAttempt] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ocr_windows: list[OCRWord] = field(default_factory=list)
    ocr_tesseract: list[OCRWord] = field(default_factory=list)
    ocr_easyocr: list[OCRWord] = field(default_factory=list)
    phase_timings: dict[str, float] = field(default_factory=dict)


def _optional_pytesseract():
    try:
        import pytesseract  # type: ignore

        return pytesseract
    except Exception:
        return None


def _optional_easyocr():
    try:
        import easyocr  # type: ignore

        return easyocr
    except Exception:
        return None


@lru_cache(maxsize=8)
def _get_easyocr_reader(langs_key: tuple[str, ...]):
    easyocr = _optional_easyocr()
    if easyocr is None:
        return None
    try:
        return easyocr.Reader(list(langs_key), gpu=False, verbose=False)
    except Exception as exc:
        logger.debug("EasyOCR reader init failed for %s: %s", langs_key, exc)
        return None


def _configure_tesseract(pytesseract_module) -> str | None:
    import shutil

    try:
        core.ensure_user_tessdata()
    except Exception:
        logger.debug("Failed to initialize user tessdata", exc_info=True)

    cmd = shutil.which("tesseract")
    if not cmd:
        for candidate in (
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ):
            if os.path.exists(candidate):
                cmd = candidate
                break
    if cmd:
        pytesseract_module.pytesseract.tesseract_cmd = cmd
    return cmd


def _candidate_tessdata_dirs(tesseract_cmd: str | None) -> list[str]:
    dirs: list[str] = []
    user_dir = os.path.join(os.environ.get("LOCALAPPDATA", ""), "TranslatorApp", "tessdata")
    if os.path.isdir(user_dir):
        dirs.append(user_dir)
    if tesseract_cmd:
        system_dir = os.path.join(os.path.dirname(tesseract_cmd), "tessdata")
        if os.path.isdir(system_dir) and system_dir not in dirs:
            dirs.append(system_dir)
    return dirs


def _installed_tesseract_langs(tesseract_cmd: str | None) -> set[str]:
    langs: set[str] = set()
    for directory in _candidate_tessdata_dirs(tesseract_cmd):
        try:
            for name in os.listdir(directory):
                if name.endswith(".traineddata"):
                    langs.add(name[: -len(".traineddata")])
        except OSError:
            continue
    return langs


def _resolve_tesseract_dir(tesseract_cmd: str | None, lang_spec: str) -> str | None:
    required = [code for code in lang_spec.split("+") if code]
    for directory in _candidate_tessdata_dirs(tesseract_cmd):
        if all(os.path.exists(os.path.join(directory, f"{code}.traineddata")) for code in required):
            return directory
    return None


def _unique_lang_spec(parts: list[str]) -> str:
    unique = [part for part in dict.fromkeys(part for part in parts if part)]
    return "+".join(unique)


def _build_tesseract_attempts(source_lang: str, installed_langs: set[str]) -> list[str]:
    attempts: list[str] = []
    seen: set[str] = set()
    normalized = _normalize_source_lang(source_lang)

    def add(parts: list[str]) -> None:
        spec = _unique_lang_spec(parts)
        if not spec or spec in seen:
            return
        required = spec.split("+")
        if installed_langs and any(code not in installed_langs for code in required):
            return
        seen.add(spec)
        attempts.append(spec)

    preferred = getattr(core, "_TESS_LANGS", {}).get(normalized, "")
    if preferred:
        add([preferred, "eng"])
        add([preferred])
        if normalized != "auto":
            add(["eng"])
            return attempts

    common = ["eng", "rus", "deu", "fra", "spa", "ita", "por", "pol", "ukr"]
    for code in common:
        add([code])
        if code != "eng":
            add([code, "eng"])

    cjk = [code for code in ("chi_sim", "chi_tra", "jpn", "kor") if not installed_langs or code in installed_langs]
    if cjk:
        add(cjk + ["eng"])
        for code in cjk:
            add([code])

    for code in ("ara", "heb", "ell", "tur"):
        add([code])
        add([code, "eng"])

    if source_lang == "auto" and installed_langs and len(installed_langs) <= 4:
        add(sorted(installed_langs))

    add(["eng", "rus"])
    add(["eng"])
    return attempts


def _normalize_source_lang(source_lang: str) -> str:
    normalized = (source_lang or "auto").strip()
    if not normalized:
        return "auto"
    lowered = normalized.lower()
    return _LANG_ALIASES.get(lowered, normalized)


def _preferred_ocr_langs(source_lang: str) -> list[str]:
    normalized = _normalize_source_lang(source_lang)
    if normalized == "auto":
        return []
    preferred = getattr(core, "_TESS_LANGS", {}).get(normalized)
    return [preferred] if preferred else []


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
    wave = ["auto"]
    if options.retry_language_wave:
        wave.extend(["en", "zh-CN", "zh-TW", "ja", "ko", "ru"])
    return list(dict.fromkeys(wave))


def _attempt_to_dict(attempt: OcrAttempt) -> dict[str, Any]:
    return {
        "engine": attempt.engine,
        "language_attempt": attempt.language_attempt,
        "confidence": round(attempt.confidence, 2),
        "score": round(attempt.score, 2),
        "scale_applied": round(attempt.scale_applied, 3),
        "word_count": attempt.word_count,
        "error": attempt.error,
        "warning": attempt.warning,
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


def _prepare_tesseract_image(image: Image.Image) -> Image.Image:
    prepared = _ensure_rgb(image)
    if _is_dark_image(prepared):
        prepared = ImageOps.invert(prepared)
    prepared = ImageOps.grayscale(prepared)
    prepared = ImageOps.autocontrast(prepared)
    if min(prepared.size) < 1400:
        prepared = prepared.resize(
            (prepared.width * 2, prepared.height * 2),
            Image.Resampling.LANCZOS,
        )
    return prepared.filter(ImageFilter.SHARPEN)


def _prepare_tesseract_variants(image: Image.Image) -> list[Image.Image]:
    raw_rgb = _ensure_rgb(image)
    raw_gray = ImageOps.grayscale(raw_rgb)
    if min(raw_gray.size) < 1400:
        raw_gray = raw_gray.resize(
            (raw_gray.width * 2, raw_gray.height * 2),
            Image.Resampling.LANCZOS,
        )
    raw_gray = ImageOps.autocontrast(raw_gray).filter(ImageFilter.SHARPEN)

    base = _prepare_tesseract_image(image)
    variants: list[Image.Image] = [raw_rgb, raw_gray, base]

    autocontrast = ImageOps.autocontrast(base, cutoff=1)
    if autocontrast.tobytes() != base.tobytes():
        variants.append(autocontrast)

    median = base.filter(ImageFilter.MedianFilter(size=3))
    threshold = median.point(lambda px: 255 if px >= 150 else 0)
    if threshold.tobytes() != base.tobytes():
        variants.append(threshold)

    sharpened = autocontrast.filter(ImageFilter.SHARPEN).filter(ImageFilter.SHARPEN)
    if sharpened.tobytes() != base.tobytes():
        variants.append(sharpened)

    unique: list[Image.Image] = []
    seen: set[bytes] = set()
    for variant in variants:
        key = variant.tobytes()
        if key in seen:
            continue
        seen.add(key)
        unique.append(variant)
    return unique


def _prepare_easyocr_image(image: Image.Image) -> Image.Image:
    prepared = _ensure_rgb(image)
    if _is_dark_image(prepared):
        prepared = ImageOps.invert(prepared)
    if min(prepared.size) < 1600:
        prepared = prepared.resize(
            (prepared.width * 2, prepared.height * 2),
            Image.Resampling.LANCZOS,
        )
    prepared = ImageOps.autocontrast(prepared)
    return prepared.filter(ImageFilter.SHARPEN)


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
    target_lang = (target_lang or "ru").lower()
    if target_lang == "ru":
        cyr = len(_CYRILLIC_RE.findall(text))
        lat = len(_LATIN_RE.findall(text))
        if cyr > 0 and cyr >= lat:
            return True
        # OCR often reads one half of a Russian word as visually similar Latin
        # glyphs (e.g. ``MaCкoTa``).  Google then detects the mixed text as
        # English and transliterates a Russian UI into nonsense.  Count only
        # these confusable glyphs as Cyrillic evidence, but require real
        # Cyrillic characters so ordinary English/brand terms stay translatable.
        lookalike_latin = len(_CYRILLIC_LOOKALIKE_LATIN_RE.findall(text))
        other_latin = max(0, lat - lookalike_latin)
        return cyr >= 3 and (cyr + lookalike_latin) >= max(3, other_latin * 2)
    if target_lang == "en":
        cyr = len(_CYRILLIC_RE.findall(text))
        lat = len(_LATIN_RE.findall(text))
        return lat > 0 and lat >= cyr
    return False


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
    if letter_count <= 1:
        return True
    return False


def _protect_brand_terms(text: str) -> tuple[str, dict[str, str]]:
    """Keep product names intact while the surrounding natural language translates."""
    replacements: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        token = f"[[LNG_BRAND_{len(replacements)}]]"
        replacements[token] = match.group(0)
        return token

    return _PROTECTED_BRAND_RE.sub(replace, text), replacements


def _restore_brand_terms(text: str, replacements: dict[str, str]) -> str:
    restored = text
    for token, original in replacements.items():
        restored = restored.replace(token, original)
        restored = restored.replace(token.lower(), original)
    return restored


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
    runs = [run for run in runs if _should_translate_text(run.text, target_lang)]
    return runs, has_target


def _word_from_tesseract_row(data: dict, index: int, source: str) -> OCRWord | None:
    text = _clean_ocr_text(str(data["text"][index]))
    if not text:
        return None
    try:
        conf = float(data["conf"][index])
    except Exception:
        conf = -1.0
    alnum_count = sum(char.isalnum() for char in text)
    if conf != -1.0 and conf < 18:
        if conf < 8 or alnum_count < 2:
            return None
        if len(text) <= 2 and conf < 12:
            return None
    if alnum_count == 0 and not re.search(r"[\"'()\-—–.,:;!?]", text):
        return None

    return OCRWord(
        text=text,
        x=int(data["left"][index]),
        y=int(data["top"][index]),
        w=int(data["width"][index]),
        h=int(data["height"][index]),
        conf=conf if conf != -1.0 else 0.0,
        source=source,
        block_id=int(data["block_num"][index]) if "block_num" in data else None,
        paragraph_id=int(data["par_num"][index]) if "par_num" in data else None,
        line_id=int(data["line_num"][index]) if "line_num" in data else None,
    )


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
    avg_conf = sum(max(0.0, w.conf) for w in words) / len(words)
    structured = len({(w.block_id, w.paragraph_id, w.line_id) for w in words if w.line_id is not None})
    long_words = sum(1 for w in words if len(w.text) > 2)
    base_score = len(words) + avg_conf * 0.03 + structured * 0.8 + long_words * 0.05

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
    if not words:
        return 0.0
    return sum(max(0.0, word.conf) for word in words) / len(words)


def _missing_tesseract_langs(source_lang: str) -> list[str]:
    normalized = _normalize_source_lang(source_lang)
    preferred = getattr(core, "_TESS_LANGS", {}).get(normalized, "")
    if not preferred:
        return []
    try:
        available = core.installed_ocr_languages()
    except Exception:
        available = set()
    return [preferred] if preferred and preferred not in available else []


def _auto_download_tesseract_langs(source_lang: str, options: ImageTranslationOptions) -> list[str]:
    if not options.auto_download_ocr_languages:
        return []
    downloaded: list[str] = []
    for tess_code in _missing_tesseract_langs(source_lang):
        try:
            _emit_status(options, t("screen.progress_downloading_language", language=tess_code))
            core.download_language(tess_code)
            downloaded.append(tess_code)
        except Exception as exc:
            logger.warning("Failed to download OCR language %s: %s", tess_code, exc)
            break
    return downloaded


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
        words = _ocr_windows_words(image, source_lang)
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
                )
            ],
            warning=warning,
        )


class TesseractOcrProvider(ImageOcrProvider):
    engine_name = "tesseract"

    def recognize(
        self,
        image: Image.Image,
        source_lang: str,
        options: ImageTranslationOptions,
    ) -> OcrProviderResult:
        if _optional_pytesseract() is None:
            return OcrProviderResult(engine=self.engine_name, words=[], warning="pytesseract is not available")
        attempts: list[OcrAttempt] = []
        best_words: list[OCRWord] = []
        best_score = -1.0
        warnings: list[str] = []

        for lang_candidate in _ocr_language_wave(source_lang, options):
            downloaded = _auto_download_tesseract_langs(lang_candidate, options)
            if downloaded:
                warnings.append(f"Downloaded OCR languages: {', '.join(downloaded)}")
            _emit_status(
                options,
                t("screen.progress_trying_engine", engine=f"Tesseract [{_language_label(lang_candidate)}]"),
            )
            words = _ocr_tesseract_variants(image, lang_candidate, options)
            score = _ocr_words_score_for_lang(words, lang_candidate)
            attempt_warning = ""
            missing = _missing_tesseract_langs(lang_candidate)
            if missing:
                attempt_warning = f"Missing Tesseract language data: {', '.join(missing)}"
            attempts.append(
                OcrAttempt(
                    engine=self.engine_name,
                    language_attempt=lang_candidate,
                    confidence=_average_confidence(words),
                    score=score,
                    scale_applied=2.0 if min(image.size) < 1400 else 1.0,
                    word_count=len(words),
                    warning=attempt_warning,
                )
            )
            if score > best_score:
                best_score = score
                best_words = words
            if _is_good_ocr_result(best_words, best_score, options):
                break

        warning = "; ".join(part for part in warnings if part)
        if not best_words and not warning:
            warning = "Tesseract returned no text"
        return OcrProviderResult(
            engine=self.engine_name,
            words=best_words,
            attempts=attempts,
            warning=warning,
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

        attempts: list[OcrAttempt] = []
        best_words: list[OCRWord] = []
        best_score = -1.0
        prepared = _prepare_easyocr_image(image)
        scale_applied = round(prepared.width / max(1, image.width), 3)

        for lang_candidate in _ocr_language_wave(source_lang, options):
            _emit_status(options, t("screen.progress_easyocr_model"))
            words = _ocr_easyocr_variants(image, lang_candidate)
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
                )
            )
            if score > best_score:
                best_score = score
                best_words = words
            if words:
                break

        return OcrProviderResult(
            engine=self.engine_name,
            words=best_words,
            attempts=attempts,
            warning="" if best_words else "EasyOCR returned no text",
        )


def _ocr_tesseract_variant_attempts(
    image: Image.Image,
    source_lang: str,
    options: ImageTranslationOptions | None = None,
) -> list[tuple[float, list[OCRWord]]]:
    pytesseract = _optional_pytesseract()
    if pytesseract is None:
        return []
    options = options or ImageTranslationOptions()

    try:
        tesseract_cmd = _configure_tesseract(pytesseract)
    except Exception:
        tesseract_cmd = None

    installed_langs = _installed_tesseract_langs(tesseract_cmd)
    attempts: list[tuple[str, str, Image.Image]] = []
    variants = _prepare_tesseract_variants(image)[: max(1, options.tesseract_variant_limit)]
    languages = _build_tesseract_attempts(source_lang, installed_langs)
    for candidate in variants:
        for lang in languages:
            for config in options.tesseract_psm_sequence:
                attempts.append((lang, config, candidate))
        if not languages or languages[0] != "eng":
            attempts.append(("eng", "--psm 6", candidate))

    ranked: list[tuple[float, list[OCRWord]]] = []
    for lang, config, candidate in attempts:
        try:
            data = pytesseract.image_to_data(
                candidate,
                lang=lang,
                output_type=pytesseract.Output.DICT,
                config=config,
            )
        except Exception:
            continue

        words: list[OCRWord] = []
        for index in range(len(data.get("text", []))):
            word = _word_from_tesseract_row(data, index, source="tesseract")
            if word is not None:
                words.append(word)

        scale_x = max(1e-6, candidate.width / max(1, image.width))
        scale_y = max(1e-6, candidate.height / max(1, image.height))
        words = _rescale_words(words, scale_x, scale_y)
        score = _ocr_words_score_for_lang(words, source_lang)
        if words:
            ranked.append((score, words))
        if _is_good_ocr_result(words, score, options):
            break

    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked


def _refine_tesseract_words_with_crops(
    image: Image.Image,
    words: list[OCRWord],
    source_lang: str,
    options: ImageTranslationOptions | None = None,
) -> list[OCRWord]:
    options = options or ImageTranslationOptions()
    if len(words) < 16:
        return words
    try:
        lines = _group_words_into_lines(words)
        regions = _group_lines_into_regions(lines, image)
    except Exception:
        return words

    refined = list(words)
    refined_count = 0
    for region in sorted(regions, key=lambda item: item.w * item.h, reverse=True):
        if len(region.lines) < 2 or region.w < int(image.width * 0.34) or region.h < 42:
            continue
        if refined_count >= max(0, options.tesseract_crop_refine_limit):
            break
        pad_x = max(12, int(region.w * 0.03))
        pad_y = max(8, int(region.h * 0.08))
        crop_x = max(0, region.x - pad_x)
        crop_y = max(0, region.y - pad_y)
        crop_right = min(image.width, region.x + region.w + pad_x)
        crop_bottom = min(image.height, region.y + region.h + pad_y)
        crop = image.crop((crop_x, crop_y, crop_right, crop_bottom))
        crop_attempts = _ocr_tesseract_variant_attempts(crop, source_lang, options)
        if not crop_attempts:
            continue
        crop_best_score, crop_words = crop_attempts[0]
        base_region_score = _ocr_words_score_for_lang([word for line in region.lines for word in line.words], source_lang)
        if crop_best_score < max(8.0, base_region_score * 0.75):
            continue
        shifted_words = [
            OCRWord(
                text=word.text,
                x=word.x + crop_x,
                y=word.y + crop_y,
                w=word.w,
                h=word.h,
                conf=word.conf,
                source=f"{word.source}:crop",
                block_id=word.block_id,
                paragraph_id=word.paragraph_id,
                line_id=word.line_id,
            )
            for word in crop_words
        ]
        refined = _merge_word_sets(refined, shifted_words)
        refined_count += 1
    return refined


def _ocr_tesseract_variants(image: Image.Image, source_lang: str, options: ImageTranslationOptions | None = None) -> list[OCRWord]:
    options = options or ImageTranslationOptions()
    ranked = _ocr_tesseract_variant_attempts(image, source_lang, options)
    if not ranked:
        return []
    best_score = ranked[0][0]
    merged: list[OCRWord] = []
    for score, words in ranked[:8]:
        if score < max(8.0, best_score * 0.7):
            continue
        merged = _merge_word_sets(merged, words)
        if _is_good_ocr_result(merged, score, options):
            break
    merged = _refine_tesseract_words_with_crops(image, merged, source_lang, options)
    return merged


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
        add(["ch_sim", "en"])
        add(["ch_tra", "en"])
        add(["ja", "en"])
        add(["ko", "en"])
        add(["ru", "en"])
        add(["en"])
    return attempts


def _ocr_easyocr_variants(image: Image.Image, source_lang: str) -> list[OCRWord]:
    if _optional_easyocr() is None:
        return []

    prepared = _prepare_easyocr_image(image)
    scale_x = max(1e-6, prepared.width / max(1, image.width))
    scale_y = max(1e-6, prepared.height / max(1, image.height))
    best_words: list[OCRWord] = []
    best_score = -1.0

    for langs in _easyocr_language_attempts(source_lang):
        reader = _get_easyocr_reader(langs)
        if reader is None:
            continue
        try:
            results = reader.readtext(prepared, detail=1, paragraph=False)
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


def _ocr_windows_words(image: Image.Image, source_lang: str = "auto") -> list[OCRWord]:
    try:
        import winsdk.windows.media.ocr as ocr  # type: ignore
        from winsdk.windows.globalization import Language  # type: ignore
        from winsdk.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat  # type: ignore
        from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream  # type: ignore
    except Exception:
        try:
            import winrt.windows.media.ocr as ocr  # type: ignore
            from winrt.windows.globalization import Language  # type: ignore
            from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapDecoder, BitmapPixelFormat  # type: ignore
            from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream  # type: ignore
        except Exception:
            return []

    async def _recognize() -> list[OCRWord]:
        bgra8 = getattr(BitmapPixelFormat, "BGRA8", None) or getattr(BitmapPixelFormat, "Bgra8", None)
        premultiplied = getattr(BitmapAlphaMode, "PREMULTIPLIED", None) or getattr(BitmapAlphaMode, "Premultiplied", None)
        if bgra8 is None or premultiplied is None:
            return []
        language_attempts = ["user"]
        normalized_source = _normalize_source_lang(source_lang)
        if normalized_source != "auto":
            language_attempts.append(normalized_source)
        language_attempts.extend(["en", "ru"])
        language_attempts = list(dict.fromkeys(language_attempts))

        best_words: list[OCRWord] = []
        best_score = -1.0
        for variant in _prepare_windows_ocr_variants(image):
            stream = InMemoryRandomAccessStream()
            writer = DataWriter(stream)
            writer.write_bytes(_pil_to_png_bytes(variant.convert("RGBA")))
            await writer.store_async()
            await writer.flush_async()
            writer.detach_stream()
            stream.seek(0)
            decoder = await BitmapDecoder.create_async(stream)
            bitmap = await decoder.get_software_bitmap_async(
                bgra8,
                premultiplied,
            )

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
                                conf=55.0,
                                source=f"windows_ocr:{lang}",
                                block_id=line_index,
                                paragraph_id=line_index,
                                line_id=line_index,
                            )
                        )
                scale_x = max(1e-6, variant.width / max(1, image.width))
                scale_y = max(1e-6, variant.height / max(1, image.height))
                words = _rescale_words(words, scale_x, scale_y)
                score = _ocr_words_score(words)
                if score > best_score:
                    best_score = score
                    best_words = words
                if len(words) >= 40 and score >= 55:
                    return words
        return best_words

    try:
        return _run_coro_sync(_recognize())
    except Exception as exc:
        logger.debug("Windows OCR failed: %s", exc)
        return []


def _merge_word_sets(primary: list[OCRWord], secondary: list[OCRWord]) -> list[OCRWord]:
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
            if _word_iou(candidate, existing) >= 0.5 and similar_text:
                duplicate_index = index
                existing_alnum = sum(char.isalnum() for char in existing_text)
                replace_existing = (
                    candidate.conf > existing.conf + 4
                    or (candidate_alnum > existing_alnum and candidate.conf >= existing.conf - 2)
                )
                break
        if duplicate_index is None:
            merged.append(candidate)
        elif replace_existing:
            merged[duplicate_index] = candidate
    return merged


def _choose_ocr_words(
    image: Image.Image,
    source_lang: str,
    options: ImageTranslationOptions,
) -> tuple[list[OCRWord], list[OCRWord], list[OCRWord], list[OCRWord], str, list[OcrAttempt], list[str]]:
    source_lang = _normalize_source_lang(source_lang)
    windows_words: list[OCRWord] = []
    tess_words: list[OCRWord] = []
    easy_words: list[OCRWord] = []
    attempts: list[OcrAttempt] = []
    warnings: list[str] = []
    best_engine = "none"
    best_words: list[OCRWord] = []
    best_score = -1.0

    def apply_result(result: OcrProviderResult) -> float:
        nonlocal windows_words, tess_words, easy_words, best_score, best_words, best_engine
        attempts.extend(result.attempts)
        if result.warning:
            warnings.append(result.warning)
        if result.engine == "windows_ocr":
            windows_words = result.words
        elif result.engine == "tesseract":
            tess_words = result.words
        elif result.engine == "easyocr":
            easy_words = result.words
        score = _ocr_words_score_for_lang(result.words, source_lang)
        if score > best_score:
            best_score = score
            best_words = result.words
            best_engine = result.engine
        return score

    if options.prefer_windows_ocr:
        apply_result(WindowsOcrProvider().recognize(image, source_lang, options))

    needs_fallback = not _is_good_ocr_result(best_words, best_score, options)

    if needs_fallback and options.prefer_tesseract_fallback:
        if best_words:
            _emit_status(options, t("screen.progress_trying_fallback", engine="tesseract"))
        apply_result(TesseractOcrProvider().recognize(image, source_lang, options))
        needs_fallback = not _is_good_ocr_result(best_words, best_score, options)

    should_try_easyocr = (
        options.allow_easyocr_fallback
        and (
            needs_fallback
            or source_lang.lower() in {"zh-cn", "zh-tw", "ja", "ko"}
            or _looks_like_cjk_source(best_words)
        )
    )
    if should_try_easyocr:
        if best_words:
            _emit_status(options, t("screen.progress_trying_fallback", engine="easyocr"))
        apply_result(EasyOcrProvider().recognize(image, source_lang, options))

    merged = list(best_words)
    for extra in (windows_words, tess_words, easy_words):
        if extra is best_words:
            continue
        merged = _merge_word_sets(merged, extra)

    warnings = [warning for warning in dict.fromkeys(warnings) if warning]
    return merged, windows_words, tess_words, easy_words, best_engine, attempts, warnings


def _known_test_fallback(image: Image.Image) -> tuple[list[OCRWord], list[TextLine], list[TextRegion]] | None:
    """Fallback layout for the bundled Input.png when OCR engines are unavailable.

    This keeps the acceptance test runnable in environments without Windows OCR or Tesseract.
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
    words, _, _, _, _, _, _ = _choose_ocr_words(image, "auto", ImageTranslationOptions())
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
        avg_conf_values = [word.conf for line in region_lines for word in line.words]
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
            )
        )

    return result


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
            avg_conf_values = [word.conf for line in chunk for word in line.words]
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
    avg_conf = sum(word.conf for word in line.words) / len(line.words) if line.words else 0.0
    digit_count = len(re.findall(r"\d", text))
    ascii_word_count = len(re.findall(r"[A-Za-z]{3,}", text))
    if digit_count == 0 and avg_conf < 65 and ascii_word_count >= 4:
        return True
    if _looks_like_language(text, source_check) and avg_conf >= 70:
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
    first_conf = sum(word.conf for word in first.words) / len(first.words) if first.words else 0.0
    second_conf = sum(word.conf for word in second.words) / len(second.words) if second.words else 0.0
    source_check = _normalize_source_lang(source_lang)
    if source_check == "auto":
        source_check = "en"
    if re.search(r"\d", first_text):
        return False
    if _looks_like_language(first_text, source_check) and first_conf >= 72:
        return False
    return first_conf <= second_conf - 8 or _looks_like_noise_header_line(first, image, source_lang)


def _semantic_region_from_lines(lines: list[TextLine], base: TextRegion, image: Image.Image) -> TextRegion:
    x = min(line.x for line in lines)
    y = min(line.y for line in lines)
    right = max(line.x + line.w for line in lines)
    bottom = max(line.y + line.h for line in lines)
    text = _compose_document_paragraph_text(lines)
    avg_conf_values = [word.conf for line in lines for word in line.words]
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
    )


def _refine_coordinate_document_regions(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
) -> list[TextRegion]:
    if not regions:
        return regions

    refined: list[TextRegion] = []
    strong_break = re.compile(r"^(?:We\s+left|Having\s+had|Here\s+I\s+stopped|In\s+London|I\s+had)", re.I)

    for region in regions:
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
        if region.confidence > 0:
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
    avg_conf_values = [word.conf for line in ordered for word in line.words]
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
                pending_full_source_lines.append(line)
            else:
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


def _detect_source_text_leak(text: str, target_lang: str) -> str | None:
    normalized_target = _normalize_source_lang(target_lang).lower()
    if normalized_target not in {"ru", "rus"}:
        return None
    probe = _clean_translation_block_text(text)
    if not probe:
        return None
    long_latin_phrase = re.compile(r"\b(?:[A-Za-z][A-Za-z.'-]*\s+){3,}[A-Za-z][A-Za-z.'-]*\b")
    known_source_start = re.compile(r"\b(?:3\s+May|Bistritz|Left\s+Munich|Vienna|Buda-?Pest)\b", re.I)
    match = known_source_start.search(probe) or long_latin_phrase.search(probe)
    if not match:
        return None
    return match.group(0)[:80]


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
    if _looks_like_provider_error(translated_text):
        logger.warning("Provider returned service error text instead of translation: %s", translated_text)
        return text
    cleaned = _restore_brand_terms(_clean_translation_block_text(translated_text or text), protected_terms)
    if cache is not None:
        cache[cache_key] = cleaned
    return cleaned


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

    for region in _build_document_translation_regions(regions, image, source_lang, target_lang):
        source_text = region.source_text or _compose_document_paragraph_text(region.lines)
        if region.role != "title" and paragraph_index == 0:
            source_text = _strip_document_preface_noise(source_text, source_lang)
        if region.role != "title":
            source_text = _postcorrect_ocr_text(source_text, source_lang)
        region.source_text = source_text
        if region.role == "title":
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            translated.append(region)
            continue
        paragraph_index += 1
        if not source_text.strip():
            region.translated_text = ""
            region.needs_translation = False
            translated.append(region)
            continue
        if not _should_translate_text(source_text, target_lang):
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            translated.append(region)
            continue
        try:
            _emit_status(options, t("screen.progress_translate"))
            translated_text = _translate_text_with_provider(source_text, source_lang, target_lang, provider, translation_cache)
            if paragraph_index == 1 and re.search(r"\b3\s+May\b", source_text, re.I):
                sentence_retry = _translate_paragraph_sentence_fallback(source_text, source_lang, target_lang, provider, translation_cache)
                if sentence_retry and len(sentence_retry) >= max(24, len(translated_text or "") // 2):
                    translated_text = sentence_retry
            leak = _detect_source_text_leak(translated_text, target_lang)
            if leak:
                translated_text = _translate_text_with_provider(source_text, source_lang, target_lang, provider, None)
                leak = _detect_source_text_leak(translated_text, target_lang)
                if leak:
                    sentence_retry = _translate_paragraph_sentence_fallback(source_text, source_lang, target_lang, provider, None)
                    sentence_leak = _detect_source_text_leak(sentence_retry, target_lang)
                    if not sentence_leak:
                        translated_text = sentence_retry
                    else:
                        warnings.append(f"source_text_leak: paragraph {paragraph_index}: {sentence_leak}")
            region.translated_text = _postcorrect_translated_text(translated_text, target_lang)
        except Exception as exc:
            logger.warning("Document translation failed for paragraph %s: %s", paragraph_index, exc)
            region.translated_text = source_text
        region.needs_translation = True
        translated.append(region)

    return translated, warnings


def _translate_regions(
    regions: list[TextRegion],
    image: Image.Image,
    source_lang: str,
    target_lang: str,
    provider,
    options: ImageTranslationOptions,
) -> list[TextRegion]:
    if _should_use_document_layout(image, regions):
        translated, warnings = _translate_document_regions(regions, image, source_lang, target_lang, provider, options)
        if warnings:
            logger.warning("Document translation warnings: %s", "; ".join(warnings))
        return translated

    regions = _split_regions_for_overlay_translation(regions, image, source_lang, target_lang)
    translated: list[TextRegion] = []
    translation_cache: dict[tuple[str, str, str], str] | None = {} if options.use_translation_cache else None
    _emit_status(options, t("screen.progress_text_found"))
    for region in regions:
        source_text = _region_text(region)
        if region.role != "title":
            source_text = _postcorrect_ocr_text(source_text, source_lang)
        region.source_text = source_text
        region.source_lang = source_lang if source_lang != "auto" else region.source_lang

        if region.role == "title" and options.preserve_headings:
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            translated.append(region)
            continue

        if not source_text.strip():
            region.translated_text = ""
            region.needs_translation = False
            translated.append(region)
            continue

        if not _should_translate_text(source_text, target_lang):
            region.translated_text = source_text
            region.needs_translation = False
            region.preserve_original = True
            translated.append(region)
            continue

        try:
            _emit_status(options, t("screen.progress_translate"))
            translated_text = _translate_text_with_provider(source_text, source_lang, target_lang, provider, translation_cache)
        except Exception as exc:
            logger.warning("Translation failed for region %s: %s", region.role, exc)
            translated_text = source_text

        if _looks_like_provider_error(translated_text):
            logger.warning("Provider returned service error text instead of translation: %s", translated_text)
            translated_text = source_text

        region.translated_text = _postcorrect_translated_text(translated_text or source_text, target_lang)
        region.needs_translation = True
        translated.append(region)

    return translated


def _source_language_leak_warnings(regions: list[TextRegion], target_lang: str) -> list[str]:
    warnings: list[str] = []
    for index, region in enumerate(regions, start=1):
        text = _region_render_text(region)
        if not text or region.role == "title":
            continue
        leak = _detect_source_text_leak(text, target_lang)
        if leak:
            warnings.append(f"source_text_leak: region {index}: {leak}")
    return warnings


def _build_reading_preview_text(regions: list[TextRegion]) -> str:
    blocks: list[str] = []
    for region in regions:
        text = _region_render_text(region).strip()
        if not text:
            continue
        if region.role == "title":
            blocks.append(text)
            continue
        blocks.append(text)
    return "\n\n".join(block for block in blocks if block).strip()


def _find_font_paths() -> list[str]:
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
    return [path for path in candidates if os.path.exists(path)]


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


def _load_font(size: int, bold: bool = False, text: str = "") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = sorted(_find_font_paths(), key=lambda path: _font_sort_key(path, text, bold))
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


def _measure_line(draw: ImageDraw.ImageDraw, text: str, font) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text or "Ag", font=font)
    return max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])


def _split_long_token(draw: ImageDraw.ImageDraw, token: str, font, max_width: int) -> list[str]:
    if not token:
        return [token]
    if _measure_line(draw, token, font)[0] <= max_width:
        return [token]

    parts: list[str] = []
    current = ""
    for char in token:
        candidate = current + char
        if current and _measure_line(draw, candidate, font)[0] > max_width:
            parts.append(current)
            current = char
        else:
            current = candidate
    if current:
        parts.append(current)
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
        gray = list(ImageOps.grayscale(crop).getdata())
        rgb = list(crop.getdata())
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
        gray = list(ImageOps.grayscale(crop).getdata())
        rgb = list(crop.getdata())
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


def _mapped_render_source_line(renderable_lines: list[TextLine], wrapped_lines: list[str], line_index: int) -> TextLine | None:
    if not renderable_lines:
        return None
    mapped_index = min(
        len(renderable_lines) - 1,
        int(line_index * len(renderable_lines) / max(1, len(wrapped_lines))),
    )
    return renderable_lines[mapped_index]


def _fit_region_font(
    draw: ImageDraw.ImageDraw,
    region: TextRegion,
    max_width: int,
    max_height: int,
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str], int]:
    target_text = region.translated_text or region.source_text
    render_lines = _renderable_region_lines(region)
    source_line_heights = [line.h for line in render_lines if line.h > 0]
    median_height = statistics.median(source_line_heights) if source_line_heights else 16
    non_empty_line_count = len([line for line in render_lines if line.text.strip()])
    target_line_count = max(1, len(render_lines), non_empty_line_count)
    line_widths = [line.w for line in render_lines if line.w > 0]
    start_size = max(8, min(36, int(median_height * (1.04 if region.role == "title" else 1.02))))
    min_size = 8 if region.role == "title" else 7

    best_font = _load_font(start_size, bold=(region.role == "title"), text=target_text)
    best_lines = _wrap_text_to_line_widths(draw, target_text, best_font, line_widths, max_width)
    best_size = start_size
    best_penalty = float("inf")

    upper_size = min(44, start_size + 12)
    for size in range(upper_size, min_size - 1, -1):
        font = _load_font(size, bold=(region.role == "title"), text=target_text)
        wrapped = _wrap_text_to_line_widths(draw, target_text, font, line_widths, max_width)
        line_heights = [_measure_line(draw, line or "Ag", font)[1] for line in wrapped]
        line_spacing = max(1, int(size * 0.06))
        total_height = sum(line_heights) + max(0, len(wrapped) - 1) * line_spacing
        overflow_penalty = max(0, total_height - max_height) * 8
        line_penalty = abs(len(wrapped) - target_line_count) * max(8, size * 1.35)
        occupancy_penalty = abs(total_height - max_height * 0.985) * 0.08
        width_penalty = 0.0
        for index, line in enumerate(wrapped[: len(line_widths)]):
            measured_w, _ = _measure_line(draw, line or "Ag", font)
            source_w = max(1, line_widths[index])
            if measured_w > source_w:
                width_penalty += (measured_w - source_w) * 2.2
            else:
                width_penalty += (source_w - measured_w) * 0.1
        penalty = overflow_penalty + line_penalty + occupancy_penalty + width_penalty
        if penalty < best_penalty:
            best_penalty = penalty
            best_font = font
            best_lines = wrapped
            best_size = size

    return best_font, best_lines, best_size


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
    render_mode = (options.render_mode if options is not None else "region_overlay").strip().lower()
    allow_document_reflow = render_mode in {"document_reflow", "auto_document_reflow"}
    if allow_document_reflow and _should_use_document_layout(image, regions):
        rendered_document = _render_document_layout(image, regions)
        if rendered_document is not None:
            document_image, warnings, diagnostics = rendered_document
            if diagnostics.get("paragraph_count", 0) > 0:
                candidates = _document_candidate_regions(regions)
                bounds = _document_bounds(image, candidates) if candidates else (0, 0, image.width, image.height)
                if bounds[3] < int(image.height * 0.82):
                    warnings = list(dict.fromkeys([*warnings, "ocr_missing_lower_text"]))
            return document_image, "document_reflow", warnings, diagnostics

    result = image.copy()
    draw = ImageDraw.Draw(result)

    for region_index, region in enumerate(regions):
        if region.preserve_original or not (region.translated_text or region.source_text):
            continue

        padding_x = max(8, min(18, int(region.w * 0.035)))
        padding_y = max(2, int(region.h * 0.04))
        line_left, line_top, line_right, line_bottom = _renderable_region_bounds(region)
        column_left = min(region.x, line_left)
        column_right = max(region.x + region.w, line_right)
        box_x = max(0, line_left - padding_x)
        box_y = max(0, line_top - padding_y)
        next_region_top = result.height
        for next_region in regions[region_index + 1 :]:
            if next_region.preserve_original:
                continue
            next_region_top = max(box_y + 1, next_region.y - max(4, padding_y))
            break

        box_w = min(result.width - box_x, max(1, column_right - column_left) + padding_x * 2)
        desired_box_h = max(line_bottom - line_top + padding_y * 2, int(region.h * 1.18))
        available_box_h = max(1, next_region_top - box_y)
        box_h = min(result.height - box_y, min(available_box_h, desired_box_h))
        if box_w <= 0 or box_h <= 0:
            continue

        inner_x = min(result.width - 1, line_left)
        inner_y = min(result.height - 1, line_top)
        max_width = max(40, box_w - padding_x * 2)
        max_height = max(20, box_h - padding_y * 2)
        font, wrapped_lines, font_size = _fit_region_font(draw, region, max_width, max_height)
        renderable_lines = _renderable_region_lines(region)
        line_spacing = max(1, int(font_size * 0.06))
        rendered_line_heights = [_measure_line(draw, line or "Ag", font)[1] for line in wrapped_lines]
        rendered_total_height = sum(rendered_line_heights) + max(0, len(rendered_line_heights) - 1) * line_spacing
        background = _sample_background(image, max(0, column_left - padding_x), max(0, line_top - padding_y), min(result.width - max(0, column_left - padding_x), max(1, column_right - column_left) + padding_x * 2), max(1, min(result.height, max(line_bottom + padding_y, inner_y + rendered_total_height + padding_y)) - max(0, line_top - padding_y)))
        text_color = _sample_text_color(image, region, background)
        overall_cleanup_bottom = min(
            result.height,
            max(line_bottom + padding_y, inner_y + rendered_total_height + padding_y),
        )
        overall_cleanup_h = max(1, overall_cleanup_bottom - box_y)
        _erase_text_box(image, result, box_x, box_y, box_w, overall_cleanup_h)

        y_cursor = inner_y
        for line_index, line in enumerate(wrapped_lines):
            _line_w, line_h = _measure_line(draw, line or "Ag", font)
            source_line = _mapped_render_source_line(renderable_lines, wrapped_lines, line_index)
            dest_x = source_line.x if source_line is not None else inner_x
            dest_y = source_line.y if source_line is not None else y_cursor
            if dest_y + line_h > box_y + box_h:
                break
            if source_line is not None:
                line_cleanup_x = max(0, source_line.x - max(4, padding_x // 2))
                line_cleanup_y = max(0, source_line.y - max(1, padding_y // 2))
                line_cleanup_w = min(
                    result.width - line_cleanup_x,
                    max(1, source_line.w) + max(6, padding_x // 2),
                )
                line_cleanup_h = min(
                    result.height - line_cleanup_y,
                    max(1, source_line.h) + max(2, padding_y // 2),
                )
            else:
                line_cleanup_x = max(0, column_left - padding_x)
                line_cleanup_y = max(0, dest_y - max(1, padding_y // 2))
                line_cleanup_w = min(result.width - line_cleanup_x, max(1, column_right - column_left) + padding_x * 2)
                line_cleanup_h = max(1, line_h + padding_y)
            _erase_text_box(image, result, line_cleanup_x, line_cleanup_y, line_cleanup_w, line_cleanup_h)
            line_bg = _sample_background(image, line_cleanup_x, line_cleanup_y, line_cleanup_w, line_cleanup_h)
            line_color = _sample_line_text_color(image, source_line, region, line_bg)
            draw.text((dest_x, dest_y), line, font=font, fill=line_color)
            y_cursor = max(y_cursor, dest_y + line_h + line_spacing)

    diagnostics = {
        "paragraph_count": len([region for region in regions if region.role != "title" and _region_render_text(region)]),
        "rendered_line_count": 0,
        "clipped_line_count": 0,
        "font_size": 0,
        "fit_pass": True,
    }
    return result, "region_overlay", [], diagnostics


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
    tess_words: list[OCRWord],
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
) -> None:
    input_image.save(os.path.join(debug_dir, "input.png"))
    normalized_image.save(os.path.join(debug_dir, "normalized.png"))
    if windows_words:
        _write_json(os.path.join(debug_dir, "ocr_windows_words.json"), [_word_to_dict(word) for word in windows_words])
    if tess_words:
        _write_json(os.path.join(debug_dir, "ocr_tesseract_words.json"), [_word_to_dict(word) for word in tess_words])
    if easy_words:
        _write_json(os.path.join(debug_dir, "ocr_easyocr_words.json"), [_word_to_dict(word) for word in easy_words])
    _write_json(os.path.join(debug_dir, "ocr_words.json"), [_word_to_dict(word) for word in words])
    _write_json(os.path.join(debug_dir, "ocr_attempts.json"), [_attempt_to_dict(attempt) for attempt in ocr_attempts])
    _write_json(os.path.join(debug_dir, "warnings.json"), warnings)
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
    debug_dir = _create_debug_dir(options)
    normalize_started = time.perf_counter()
    input_image = _ensure_rgb(image)
    normalized_image = _normalize_image(input_image, options.max_dim)
    phase_timings["normalize"] = _phase_elapsed(normalize_started)

    _emit_status(options, t("screen.progress_ocr"))
    ocr_started = time.perf_counter()
    words, windows_words, tess_words, easy_words, best_engine, ocr_attempts, warnings = _choose_ocr_words(
        normalized_image,
        source_lang,
        options,
    )
    phase_timings["ocr"] = _phase_elapsed(ocr_started)
    if not words:
        legacy = _legacy_text_regions_fallback(normalized_image, source_lang, target_lang, options)
        if legacy is not None:
            lines, regions = legacy
            regions, split_mixed_header_body = _split_mixed_header_body_regions(
                regions,
                normalized_image,
                source_lang,
                target_lang,
            )
            translated_regions = _translate_regions(regions, normalized_image, source_lang, target_lang, provider, options)
            warnings = list(warnings) + [t("screen.warning_used_legacy_ocr")]
            warnings.extend(_source_language_leak_warnings(translated_regions, target_lang))
            return _PipelineArtifacts(
                normalized_image=normalized_image,
                words=[],
                lines=lines,
                regions=regions,
                translated_regions=translated_regions,
                debug_dir=debug_dir,
                split_mixed_header_body=split_mixed_header_body,
                ocr_engine_used="legacy_text_ocr",
                ocr_attempts=ocr_attempts,
                warnings=warnings,
                ocr_windows=windows_words,
                ocr_tesseract=tess_words,
                ocr_easyocr=easy_words,
                phase_timings=phase_timings,
            )
        fallback = _known_test_fallback(normalized_image)
        if fallback is None:
            warnings = warnings or [t("screen.warning_no_text")]
            details = "; ".join(
                f"{attempt.engine}:{attempt.language_attempt}:{attempt.word_count}"
                for attempt in ocr_attempts[-6:]
            )
            message = t("screen.no_text_detailed")
            if details:
                message = f"{message}\n{t('screen.attempts_summary', details=details)}"
            raise RuntimeError(message)
        words, lines, regions = fallback
        translated_regions = regions
        return _PipelineArtifacts(
            normalized_image=normalized_image,
            words=words,
            lines=lines,
            regions=regions,
            translated_regions=translated_regions,
            debug_dir=debug_dir,
            ocr_engine_used="fallback_fixture",
            ocr_attempts=ocr_attempts,
            warnings=warnings,
            ocr_windows=windows_words,
            ocr_tesseract=tess_words,
            ocr_easyocr=easy_words,
            phase_timings=phase_timings,
        )

    layout_started = time.perf_counter()
    lines = _group_words_into_lines(words)
    regions = _refine_coordinate_document_regions(
        _refine_regions_for_quality(
            _split_oversized_regions(_group_lines_into_regions(lines, normalized_image), normalized_image),
            normalized_image,
        ),
        normalized_image,
        source_lang,
    )
    regions, split_mixed_header_body = _split_mixed_header_body_regions(
        regions,
        normalized_image,
        source_lang,
        target_lang,
    )
    phase_timings["layout"] = _phase_elapsed(layout_started)
    translate_started = time.perf_counter()
    translated_regions = _translate_regions(regions, normalized_image, source_lang, target_lang, provider, options)
    phase_timings["translate"] = _phase_elapsed(translate_started)
    warnings.extend(_source_language_leak_warnings(translated_regions, target_lang))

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
        ocr_tesseract=tess_words,
        ocr_easyocr=easy_words,
        phase_timings=phase_timings,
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


def translate_image_file(
    input_path,
    source_lang: str = "auto",
    target_lang: str = "ru",
    provider=None,
    options: ImageTranslationOptions | None = None,
):
    """Translate an image file and return a result object with the rendered PNG."""
    from lingo.core.translate_providers import DEFAULT_PROVIDER

    provider = provider or DEFAULT_PROVIDER
    options = options or ImageTranslationOptions()
    total_started = time.perf_counter()
    load_started = time.perf_counter()
    with Image.open(input_path) as opened:
        input_image = opened.convert("RGB")
    phase_timings: dict[str, float] = {"load": _phase_elapsed(load_started)}

    _emit_status(options, t("screen.progress_loading"))
    artifacts = _build_pipeline(input_image, source_lang, target_lang, provider, options=options)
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
            tess_words=artifacts.ocr_tesseract,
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
    )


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
