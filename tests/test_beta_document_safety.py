from __future__ import annotations

from pathlib import Path

import pytest

from lingo.core.doc_translator import DocumentTranslationCancelled, _atomic_save, _check_cancelled


def test_atomic_save_does_not_replace_result_when_writer_fails(tmp_path: Path) -> None:
    output = tmp_path / "result.docx"
    output.write_text("old", encoding="utf-8")

    def fail(path: str) -> None:
        Path(path).write_text("partial", encoding="utf-8")
        raise RuntimeError("provider failed")

    with pytest.raises(RuntimeError):
        _atomic_save(fail, str(output))
    assert output.read_text(encoding="utf-8") == "old"


def test_cancellation_is_observed_before_writing() -> None:
    with pytest.raises(DocumentTranslationCancelled):
        _check_cancelled(lambda: True)
