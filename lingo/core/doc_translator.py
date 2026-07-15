"""Safe document translation for the beta release.

DOCX keeps the Word document structure; PDF support is deliberately limited to
extractable text and produces a new translated document.  Source files are
never overwritten and all results are committed atomically.
"""

from __future__ import annotations

import html
import io
import os
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable

from lingo.core.logging import get_logger

logger = get_logger(__name__)
ProgressCallback = Callable[[int, int, str], None]
CancelCallback = Callable[[], bool]


class DocumentTranslationError(RuntimeError):
    """User-facing, recoverable document translation failure."""


class DocumentTranslationCancelled(DocumentTranslationError):
    pass


def _check_cancelled(callback: CancelCallback | None) -> None:
    if callback and callback():
        raise DocumentTranslationCancelled("Перевод документа отменён")


def _atomic_save(write: Callable[[str], None], output_path: str) -> str:
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".lingo-", suffix=output.suffix, dir=str(output.parent))
    os.close(fd)
    try:
        write(temporary)
        os.replace(temporary, output)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return str(output)


class DocTranslator(ABC):
    @property
    @abstractmethod
    def supported_extensions(self) -> list[str]: ...

    @abstractmethod
    def translate_file(self, input_path: str, output_path: str, source_lang: str,
                       target_lang: str, provider, progress: ProgressCallback | None = None,
                       is_cancelled: CancelCallback | None = None) -> str: ...

    def can_handle(self, file_path: str) -> bool:
        return Path(file_path).suffix.lower() in self.supported_extensions


class DocxTranslator(DocTranslator):
    @property
    def supported_extensions(self) -> list[str]:
        return [".docx"]

    @staticmethod
    def _paragraphs(document):
        """Yield document, table and header/footer paragraphs once each."""
        seen_cells: set[int] = set()
        for paragraph in document.paragraphs:
            yield paragraph

        def table_paragraphs(table):
            for row in table.rows:
                for cell in row.cells:
                    if id(cell._tc) in seen_cells:
                        continue
                    seen_cells.add(id(cell._tc))
                    yield from cell.paragraphs
                    for nested in cell.tables:
                        yield from table_paragraphs(nested)

        for table in document.tables:
            yield from table_paragraphs(table)
        for section in document.sections:
            for part in (section.header, section.footer):
                yield from part.paragraphs
                for table in part.tables:
                    yield from table_paragraphs(table)

    @staticmethod
    def _replace_text(paragraph, translated: str) -> None:
        # Keeping the first run preserves the paragraph's primary inline style,
        # font and direction; clearing remaining runs preserves paragraph-level
        # layout without creating a duplicate text node.
        if paragraph.runs:
            paragraph.runs[0].text = translated
            for run in paragraph.runs[1:]:
                run.text = ""
        else:
            paragraph.add_run(translated)

    def translate_file(self, input_path, output_path, source_lang, target_lang, provider,
                       progress=None, is_cancelled=None) -> str:
        from docx import Document
        try:
            document = Document(input_path)
        except Exception as exc:
            raise DocumentTranslationError("Не удалось открыть DOCX-документ") from exc
        paragraphs = [p for p in self._paragraphs(document) if p.text and p.text.strip()]
        total = max(len(paragraphs), 1)
        for index, paragraph in enumerate(paragraphs, start=1):
            _check_cancelled(is_cancelled)
            translated = provider.translate(paragraph.text, source_lang, target_lang)
            if translated:
                self._replace_text(paragraph, translated)
            if progress:
                progress(index, total, "DOCX")
        _check_cancelled(is_cancelled)
        return _atomic_save(document.save, output_path)


class PdfTranslator(DocTranslator):
    @property
    def supported_extensions(self) -> list[str]:
        return [".pdf"]

    def translate_file(self, input_path, output_path, source_lang, target_lang, provider,
                       progress=None, is_cancelled=None) -> str:
        from PyPDF2 import PdfReader, PdfWriter
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.enums import TA_LEFT
        from reportlab.platypus import Paragraph
        from reportlab.pdfgen import canvas
        try:
            reader = PdfReader(input_path)
        except Exception as exc:
            raise DocumentTranslationError("Не удалось открыть PDF") from exc
        if reader.is_encrypted:
            raise DocumentTranslationError("Защищённые паролем PDF пока не поддерживаются")
        extracted = []
        for page in reader.pages:
            try:
                extracted.append(page.extract_text() or "")
            except Exception as exc:
                raise DocumentTranslationError("Не удалось извлечь текст из PDF") from exc
        if not any(text.strip() for text in extracted):
            raise DocumentTranslationError("PDF не содержит извлекаемого текста. Для сканов используйте перевод изображения.")
        writer = PdfWriter()
        style = getSampleStyleSheet()["Normal"]
        style.fontName, style.fontSize, style.leading, style.alignment = "Helvetica", 10, 12, TA_LEFT
        for number, (page, text) in enumerate(zip(reader.pages, extracted), start=1):
            _check_cancelled(is_cancelled)
            if not text.strip():
                writer.add_page(page)
                continue
            chunks = [line.strip() for line in text.splitlines() if line.strip()]
            translated = []
            for chunk in chunks:
                _check_cancelled(is_cancelled)
                translated.append(provider.translate(chunk, source_lang, target_lang) or chunk)
            width, height = float(page.mediabox.width), float(page.mediabox.height)
            packet = io.BytesIO()
            surface = canvas.Canvas(packet, pagesize=(width, height))
            y = height - 42
            for chunk in translated:
                paragraph = Paragraph(html.escape(chunk).replace("\n", "<br/>"), style)
                _, needed = paragraph.wrap(width - 80, height)
                if y - needed < 42:
                    break
                paragraph.drawOn(surface, 40, y - needed)
                y -= needed + 7
            surface.save()
            packet.seek(0)
            rendered = PdfReader(packet)
            writer.add_page(rendered.pages[0])
            if progress:
                progress(number, len(reader.pages), "PDF")
        _check_cancelled(is_cancelled)
        return _atomic_save(lambda path: _write_pdf(writer, path), output_path)


def _write_pdf(writer, path: str) -> None:
    with open(path, "wb") as stream:
        writer.write(stream)


ALL_TRANSLATORS: list[DocTranslator] = [DocxTranslator(), PdfTranslator()]


def get_translator_for_file(file_path: str) -> DocTranslator | None:
    return next((translator for translator in ALL_TRANSLATORS if translator.can_handle(file_path)), None)
