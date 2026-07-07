"""Перевод документов — Word (DOCX) и PDF.

Сохраняет форматирование оригинала, заменяя текст на перевод.
"""

from __future__ import annotations

import io
import os
from abc import ABC, abstractmethod
from pathlib import Path

from lingo.core.logging import get_logger

logger = get_logger(__name__)


class DocTranslator(ABC):
    """Базовый интерфейс переводчика документов."""

    @property
    @abstractmethod
    def supported_extensions(self) -> list[str]:
        """Поддерживаемые расширения (например, ['.docx'])."""

    @abstractmethod
    def translate_file(
        self,
        input_path: str,
        output_path: str,
        source_lang: str,
        target_lang: str,
        provider,
    ) -> str:
        """Перевести файл. Возвращает путь к результату."""

    @abstractmethod
    def can_handle(self, file_path: str) -> bool:
        """Может ли этот переводчик обработать файл."""


class DocxTranslator(DocTranslator):
    """Перевод Word (DOCX) документов."""

    @property
    def supported_extensions(self) -> list[str]:
        return [".docx"]

    def can_handle(self, file_path: str) -> bool:
        return Path(file_path).suffix.lower() in self.supported_extensions

    def translate_file(
        self,
        input_path: str,
        output_path: str,
        source_lang: str,
        target_lang: str,
        provider,
    ) -> str:
        from docx import Document

        logger.info("DOCX перевод: %s -> %s (%s -> %s)", input_path, output_path, source_lang, target_lang)

        doc = Document(input_path)
        self._translate_paragraphs(doc.paragraphs, source_lang, target_lang, provider)

        for table in doc.tables:
            self._translate_table(table, source_lang, target_lang, provider)

        for section in doc.sections:
            for header_footer in [section.header, section.footer]:
                if header_footer:
                    self._translate_paragraphs(header_footer.paragraphs, source_lang, target_lang, provider)

        doc.save(output_path)
        logger.info("DOCX сохранён: %s", output_path)
        return output_path

    def _translate_paragraphs(self, paragraphs, source_lang: str, target_lang: str, provider) -> None:
        for para in paragraphs:
            if not para.text.strip():
                continue

            full_text = para.text
            translated = provider.translate(full_text, source_lang, target_lang)

            if not translated:
                continue

            if para.runs:
                first_run = para.runs[0]
                first_run.text = translated
                for run in para.runs[1:]:
                    run.text = ""
            else:
                para.text = translated

    def _translate_table(self, table, source_lang: str, target_lang: str, provider) -> None:
        for row in table.rows:
            for cell in row.cells:
                self._translate_paragraphs(cell.paragraphs, source_lang, target_lang, provider)


class PdfTranslator(DocTranslator):
    """Перевод PDF документов."""

    @property
    def supported_extensions(self) -> list[str]:
        return [".pdf"]

    def can_handle(self, file_path: str) -> bool:
        return Path(file_path).suffix.lower() in self.supported_extensions

    def translate_file(
        self,
        input_path: str,
        output_path: str,
        source_lang: str,
        target_lang: str,
        provider,
    ) -> str:
        from PyPDF2 import PdfReader, PdfWriter
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import Paragraph
        from reportlab.lib.enums import TA_LEFT

        logger.info("PDF перевод: %s -> %s (%s -> %s)", input_path, output_path, source_lang, target_lang)

        reader = PdfReader(input_path)
        writer = PdfWriter()

        styles = getSampleStyleSheet()
        style = styles["Normal"]
        style.fontName = "Helvetica"
        style.fontSize = 10
        style.leading = 12

        for page_num in range(len(reader.pages)):
            page = reader.pages[page_num]
            text = page.extract_text() or ""

            if not text.strip():
                writer.add_page(page)
                continue

            paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
            translated_paragraphs = []

            for para_text in paragraphs:
                try:
                    translated = provider.translate(para_text, source_lang, target_lang)
                    translated_paragraphs.append(translated if translated else para_text)
                except Exception as e:
                    logger.warning("Ошибка перевода параграфа: %s", e)
                    translated_paragraphs.append(para_text)

            page_width = float(page.mediabox.width)
            page_height = float(page.mediabox.height)

            packet = io.BytesIO()
            c = canvas.Canvas(packet, pagesize=(page_width, page_height))

            y = page_height - 40
            for para_text in translated_paragraphs:
                p = Paragraph(para_text, style)
                w, h = p.wrap(page_width - 80, page_height)
                if y - h < 40:
                    break
                p.drawOn(c, 40, y - h)
                y -= h + 6

            c.save()
            packet.seek(0)

            try:
                new_reader = PdfReader(packet)
                if new_reader.pages:
                    writer.add_page(new_reader.pages[0])
                else:
                    writer.add_page(page)
            except Exception:
                writer.add_page(page)

        with open(output_path, "wb") as f:
            writer.write(f)

        logger.info("PDF сохранён: %s", output_path)
        return output_path


ALL_TRANSLATORS: list[DocTranslator] = [
    DocxTranslator(),
    PdfTranslator(),
]


def get_translator_for_file(file_path: str) -> DocTranslator | None:
    """Найти подходящий переводчик для файла."""
    for translator in ALL_TRANSLATORS:
        if translator.can_handle(file_path):
            return translator
    return None
