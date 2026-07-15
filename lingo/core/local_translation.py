"""Local translation provider backed by an audited application sidecar.

Models are never Python packages and are not executed.  The sidecar receives a
JSON request over stdin and exits after the request, which makes cancellation
and memory release deterministic on Windows.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from lingo.core.model_manager import ModelManager
from lingo.core.translate_providers import BatchTranslationResult, TranslationProvider


class FastLocalProvider(TranslationProvider):
    def __init__(self, manager: ModelManager | None = None, *, runner: Callable[[dict, float], dict] | None = None) -> None:
        self.manager = manager or ModelManager()
        self._runner = runner
        self._active: subprocess.Popen | None = None
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return "Local Fast Pack"

    @property
    def is_available(self) -> bool:
        return self._runner is not None or self.manager.find_tier("fast") is not None

    def capabilities(self) -> dict[str, object]:
        return {"batch": True, "local": True, "premium": False, "sidecar": True}

    def health(self) -> dict[str, object]:
        manifest = self.manager.find_tier("fast")
        return {"available": self.is_available, "backend": "local_fast", "model_version": manifest.revision if manifest else ""}

    def cancel(self) -> None:
        with self._lock:
            if self._active and self._active.poll() is None:
                self._active.terminate()

    def translate(self, text: str, source: str, target: str) -> str:
        result = self.translate_many([text], source, target)
        return result.translations[0] if result.translations else ""

    def translate_many(self, texts: list[str], source: str, target: str, *, timeout_seconds: float = 8.0, max_chars: int = 4000, max_requests: int = 0, use_cache: bool = True) -> BatchTranslationResult:
        started = time.perf_counter()
        if not texts:
            return BatchTranslationResult([])
        manifest = self.manager.find_tier("fast")
        if not manifest and not self._runner:
            return BatchTranslationResult([""] * len(texts), errors={index: "local_model_not_installed" for index in range(len(texts))}, backend="local_fast")
        request = {"model": str(self.manager.artifact_path(manifest)) if manifest else "", "source": source, "target": target, "items": [{"id": str(index), "text": text[:max_chars]} for index, text in enumerate(texts)]}
        try:
            response = self._runner(request, timeout_seconds) if self._runner else self._run_sidecar(request, timeout_seconds)
            items = response.get("items", []) if isinstance(response, dict) else []
            values = {str(item.get("id")): str(item.get("text", "")) for item in items if isinstance(item, dict)}
            output = [values.get(str(index), "") for index in range(len(texts))]
            errors = {index: "local_invalid_response" for index, value in enumerate(output) if not value}
            return BatchTranslationResult(output, errors=errors, backend="local_fast", elapsed_seconds=time.perf_counter() - started)
        except subprocess.TimeoutExpired:
            self.cancel()
            return BatchTranslationResult([""] * len(texts), timed_out=True, errors={index: "local_timeout" for index in range(len(texts))}, backend="local_fast", elapsed_seconds=time.perf_counter() - started)
        except Exception:
            return BatchTranslationResult([""] * len(texts), errors={index: "local_unavailable" for index in range(len(texts))}, backend="local_fast", elapsed_seconds=time.perf_counter() - started)

    def _run_sidecar(self, request: dict, timeout_seconds: float) -> dict:
        runtime = os.environ.get("LINGO_FAST_TRANSLATION_RUNTIME", "")
        if not runtime or not Path(runtime).is_file():
            raise RuntimeError("Audited local translation runtime is not bundled")
        with self._lock:
            self._active = subprocess.Popen([runtime, "--json-stdin"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            process = self._active
        try:
            stdout, _ = process.communicate(json.dumps(request, ensure_ascii=False), timeout=timeout_seconds)
            return json.loads(stdout)
        finally:
            with self._lock:
                self._active = None
