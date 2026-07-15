"""Stage the installed 64-bit Tesseract runtime for PyInstaller packaging."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "runtime" / "tesseract"
USER_TESSDATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "TranslatorApp" / "tessdata"
REQUIRED_LANGUAGES = ("eng", "rus")
OPTIONAL_LANGUAGES = ("osd", "chi_sim", "jpn", "kor")


def _source_candidates(explicit: str) -> list[Path]:
    candidates: list[Path] = []
    for raw in (explicit, os.environ.get("LINGO_TESSERACT_DIR", "")):
        if raw:
            candidates.append(Path(raw))
    command = shutil.which("tesseract")
    if command:
        candidates.append(Path(command).resolve().parent)
    candidates.extend(
        [
            Path(r"C:\Program Files\Tesseract-OCR"),
            Path(r"C:\Program Files (x86)\Tesseract-OCR"),
        ]
    )
    return list(dict.fromkeys(candidates))


def _find_source(explicit: str) -> Path:
    for candidate in _source_candidates(explicit):
        if (candidate / "tesseract.exe").is_file():
            return candidate
    raise FileNotFoundError(
        "Tesseract 5 was not found. Install the Windows build or set "
        "LINGO_TESSERACT_DIR before building Lingo."
    )


def _find_language_file(source: Path, language: str) -> Path | None:
    for directory in (source / "tessdata", USER_TESSDATA):
        candidate = directory / f"{language}.traineddata"
        if candidate.is_file():
            return candidate
    return None


def stage(source: Path, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix="lingo-tesseract-", dir=output.parent))
    try:
        shutil.copy2(source / "tesseract.exe", temporary / "tesseract.exe")
        for library in source.glob("*.dll"):
            shutil.copy2(library, temporary / library.name)
        for document_name in ("LICENSE", "LICENSE.txt", "README.md"):
            document = source / document_name
            if document.is_file():
                shutil.copy2(document, temporary / document.name)

        tessdata_output = temporary / "tessdata"
        tessdata_output.mkdir()
        missing: list[str] = []
        for language in (*REQUIRED_LANGUAGES, *OPTIONAL_LANGUAGES):
            language_file = _find_language_file(source, language)
            if language_file is None:
                if language in REQUIRED_LANGUAGES:
                    missing.append(language)
                continue
            shutil.copy2(language_file, tessdata_output / language_file.name)
        if missing:
            raise FileNotFoundError(f"Missing required Tesseract language data: {', '.join(missing)}")

        if output.exists():
            shutil.rmtree(output)
        temporary.replace(output)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()
    try:
        source = _find_source(args.source)
        stage(source, Path(args.output).resolve())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"Tesseract runtime staged from {source} to {Path(args.output).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
