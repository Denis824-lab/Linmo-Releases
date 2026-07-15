"""Fast local Tesseract OCR used by the visual-translation pipeline.

The module performs one bounded ``image_to_data`` invocation.  It supports a
bundled runtime, a regular system installation, and the existing per-user
tessdata directory without downloading anything on the translation path.
"""

from __future__ import annotations

import os
import csv
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps


USER_TESSDATA = Path(
    os.environ.get("LOCALAPPDATA", str(Path.home()))
) / "TranslatorApp" / "tessdata"

_LANGUAGE_MAP = {
    "auto": ("eng", "rus"),
    "en": ("eng",),
    "ru": ("rus", "eng"),
    "uk": ("ukr", "eng"),
    "de": ("deu", "eng"),
    "fr": ("fra", "eng"),
    "es": ("spa", "eng"),
    "it": ("ita", "eng"),
    "pt": ("por", "eng"),
    "pl": ("pol", "eng"),
    "zh-cn": ("chi_sim", "eng"),
    "zh-tw": ("chi_tra", "eng"),
    "ja": ("jpn", "eng"),
    "ko": ("kor", "eng"),
}


@dataclass
class FastTesseractResult:
    words: list[dict] = field(default_factory=list)
    language_spec: str = ""
    elapsed_seconds: float = 0.0
    warning: str = ""


def _application_root() -> Path:
    frozen_root = getattr(sys, "_MEIPASS", "")
    if frozen_root:
        return Path(frozen_root)
    return Path(__file__).resolve().parents[2]


def find_tesseract_command() -> str | None:
    """Return a bundled or system Tesseract executable."""
    roots = (_application_root(), Path.cwd())
    candidates = [
        *(root / "runtime" / "tesseract" / "tesseract.exe" for root in roots),
        *(root / "tesseract" / "tesseract.exe" for root in roots),
        Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
    ]
    path_command = shutil.which("tesseract")
    if path_command:
        candidates.insert(0, Path(path_command))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _tessdata_directories(command: str) -> list[Path]:
    directories: list[Path] = []
    configured = os.environ.get("TESSDATA_PREFIX", "").strip()
    if configured:
        directories.append(Path(configured))
    directories.extend(
        [
            USER_TESSDATA,
            _application_root() / "runtime" / "tesseract" / "tessdata",
            _application_root() / "tesseract" / "tessdata",
            Path(command).resolve().parent / "tessdata",
        ]
    )
    unique: list[Path] = []
    for directory in directories:
        if directory.is_dir() and directory not in unique:
            unique.append(directory)
    return unique


def _resolve_languages(source_lang: str, directories: list[Path]) -> tuple[str, Path | None]:
    requested = _LANGUAGE_MAP.get((source_lang or "auto").lower(), ("eng",))
    for directory in directories:
        installed = {
            path.name[: -len(".traineddata")]
            for path in directory.glob("*.traineddata")
        }
        selected = [language for language in requested if language in installed]
        if selected:
            return "+".join(selected), directory
    return "", None


def _prepare_image(image: Image.Image) -> Image.Image:
    prepared = image.convert("RGB")
    grayscale = ImageOps.autocontrast(ImageOps.grayscale(prepared))
    # Invert dark screenshots once; never create multiple full-size variants.
    corners = [
        grayscale.getpixel((0, 0)),
        grayscale.getpixel((grayscale.width - 1, 0)),
        grayscale.getpixel((0, grayscale.height - 1)),
        grayscale.getpixel((grayscale.width - 1, grayscale.height - 1)),
    ]
    prepared = ImageOps.invert(grayscale) if sum(corners) / len(corners) < 96 else grayscale
    # Preserve small UI glyphs.  Native screenshots are already an efficient
    # Tesseract input; only genuinely large captures are bounded.
    if max(prepared.size) > 2000:
        ratio = 2000 / max(prepared.size)
        prepared = prepared.resize(
            (max(1, round(prepared.width * ratio)), max(1, round(prepared.height * ratio))),
            Image.Resampling.LANCZOS,
        )
    return prepared


def recognize_fast(
    image: Image.Image,
    source_lang: str = "auto",
    timeout_seconds: float = 1.75,
    cancel_event: threading.Event | None = None,
    layout_hint: str = "screenshot",
) -> FastTesseractResult:
    """Recognize words in one native-resolution, deadline-bound pass."""
    started = time.perf_counter()
    command = find_tesseract_command()
    if not command:
        return FastTesseractResult(
            elapsed_seconds=time.perf_counter() - started,
            warning="Tesseract unavailable: executable not found",
        )
    language_spec, tessdata = _resolve_languages(source_lang, _tessdata_directories(command))
    if not language_spec or tessdata is None:
        return FastTesseractResult(
            elapsed_seconds=time.perf_counter() - started,
            warning="Tesseract unavailable: compatible language data not found",
        )

    cancel_event = cancel_event or threading.Event()
    timeout_seconds = max(0.25, timeout_seconds)
    words: list[dict] = []
    try:
        with tempfile.TemporaryDirectory(prefix="lingo-tesseract-") as temp_dir:
            temp_root = Path(temp_dir)
            input_path = temp_root / "input.png"
            output_base = temp_root / "result"
            prepared = _prepare_image(image)
            scale_x = prepared.width / max(1, image.width)
            scale_y = prepared.height / max(1, image.height)
            prepared.save(input_path, format="PNG", optimize=False)
            command_line = [
                command,
                str(input_path),
                str(output_base),
                "-l",
                language_spec,
                "--psm",
                "11" if layout_hint == "screenshot" else "6",
                "--tessdata-dir",
                str(tessdata),
                "-c",
                "tessedit_create_tsv=1",
            ]
            creationflags = 0
            if os.name == "nt":
                creationflags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
            process = subprocess.Popen(
                command_line,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            deadline = started + timeout_seconds
            while process.poll() is None:
                if cancel_event.wait(timeout=0.015):
                    process.terminate()
                    try:
                        process.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=0.2)
                    return FastTesseractResult(
                        language_spec=language_spec,
                        elapsed_seconds=time.perf_counter() - started,
                        warning="Tesseract cancelled after faster OCR result",
                    )
                if time.perf_counter() >= deadline:
                    process.terminate()
                    try:
                        process.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=0.2)
                    return FastTesseractResult(
                        language_spec=language_spec,
                        elapsed_seconds=time.perf_counter() - started,
                        warning="Tesseract timed out: deadline exceeded",
                    )
            if process.returncode:
                return FastTesseractResult(
                    language_spec=language_spec,
                    elapsed_seconds=time.perf_counter() - started,
                    warning=f"Tesseract failed with exit code {process.returncode}",
                )
            tsv_path = output_base.with_suffix(".tsv")
            with tsv_path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                for row in csv.DictReader(handle, delimiter="\t"):
                    text = str(row.get("text", "") or "").strip()
                    try:
                        confidence = float(row.get("conf", -1))
                    except (TypeError, ValueError):
                        confidence = -1.0
                    if not text or confidence < 20:
                        continue
                    words.append(
                        {
                            "text": text,
                            "conf": confidence,
                            "x": round(int(row.get("left", 0)) / max(scale_x, 0.001)),
                            "y": round(int(row.get("top", 0)) / max(scale_y, 0.001)),
                            "w": max(1, round(int(row.get("width", 0)) / max(scale_x, 0.001))),
                            "h": max(1, round(int(row.get("height", 0)) / max(scale_y, 0.001))),
                            "block": int(row.get("block_num", 0)),
                            "par": int(row.get("par_num", 0)),
                            "line": int(row.get("line_num", 0)),
                        }
                    )
    except Exception as exc:
        return FastTesseractResult(
            language_spec=language_spec,
            elapsed_seconds=time.perf_counter() - started,
            warning=f"Tesseract failed: {exc}",
        )
    return FastTesseractResult(
        words=words,
        language_spec=language_spec,
        elapsed_seconds=time.perf_counter() - started,
        warning="" if words else "Tesseract returned no text",
    )


def ocr_multilang(image: Image.Image, source_lang: str = "auto") -> list[dict]:
    """Compatibility wrapper for callers that only consume OCR dictionaries."""
    return recognize_fast(image, source_lang).words
