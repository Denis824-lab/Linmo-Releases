"""Shared translation-block contract for visual and future DOM translators.

The module deliberately contains no Qt, browser, or OCR dependency.  It lets
the pipeline exchange the same stable object whether text came from pixels or
from a browser text node.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Iterable, Mapping


class TranslationBlockSource(StrEnum):
    OCR = "ocr"
    DOM = "dom"


@dataclass(slots=True)
class TranslationBlock:
    id: str
    original_text: str
    translated_text: str = ""
    status: str = "pending"
    confidence: float = 0.0
    source: TranslationBlockSource = TranslationBlockSource.OCR
    context: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


class OcrTranslationBlockAdapter:
    """Convert an OCR region without coupling the common contract to PIL."""

    @staticmethod
    def from_region(region: Any, index: int) -> TranslationBlock:
        return TranslationBlock(
            id=f"ocr:{index}",
            original_text=str(getattr(region, "source_text", "") or ""),
            translated_text=str(getattr(region, "translated_text", "") or ""),
            status=str(getattr(region, "translation_status", "pending") or "pending"),
            confidence=float(getattr(region, "quality_score", 0.0) or 0.0),
            source=TranslationBlockSource.OCR,
            context={
                "bounds": {
                    "x": int(getattr(region, "x", 0)), "y": int(getattr(region, "y", 0)),
                    "width": int(getattr(region, "w", 0)), "height": int(getattr(region, "h", 0)),
                },
                "zone": str(getattr(region, "zone_id", "main") or "main"),
            },
            metadata={
                "reason": str(getattr(region, "status_reason", "") or ""),
                "render_status": str(getattr(region, "render_status", "pending") or "pending"),
                "role": str(getattr(region, "role", "paragraph") or "paragraph"),
                "confidence_available": bool(getattr(region, "confidence_available", True)),
                "geometry_score": float(getattr(region, "geometry_score", 1.0) or 0.0),
                "geometry_safe": bool(getattr(region, "geometry_safe", True)),
                "geometry_reason": str(getattr(region, "geometry_reason", "") or ""),
            },
        )


class DOMTranslationAdapter:
    """Pure adapter for serialised DOM text nodes; no browser integration yet."""

    @staticmethod
    def from_nodes(nodes: Iterable[Mapping[str, Any]]) -> list[TranslationBlock]:
        blocks: list[TranslationBlock] = []
        for index, node in enumerate(nodes):
            text = str(node.get("text", "") or "").strip()
            if not text:
                continue
            node_id = str(node.get("id") or f"dom:{index}")
            blocks.append(
                TranslationBlock(
                    id=node_id,
                    original_text=text,
                    translated_text=str(node.get("translated_text", "") or ""),
                    status=str(node.get("status", "pending") or "pending"),
                    confidence=float(node.get("confidence", 1.0) or 0.0),
                    source=TranslationBlockSource.DOM,
                    context={"css_path": str(node.get("css_path", "") or "")},
                    metadata=dict(node.get("metadata", {}) or {}),
                )
            )
        return blocks
