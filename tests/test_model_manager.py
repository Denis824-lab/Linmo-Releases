from __future__ import annotations

import hashlib
import json
from lingo.core.model_manager import ModelManager, ModelManifest, ModelPackageError


def _manifest(payload: bytes) -> ModelManifest:
    return ModelManifest.from_mapping({"model_id": "fast-pack", "revision": "r1", "url": "https://example.invalid/model.gguf", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(), "license": "Apache-2.0", "attribution": "Example", "runtime": "llama.cpp", "runtime_version": "1", "format": "gguf", "languages": ["en", "ru"], "tier": "fast"})


def test_verified_package_is_discovered(tmp_path) -> None:
    payload = b"verified model data"
    manager = ModelManager(tmp_path); manifest = _manifest(payload)
    destination = manager.package_path(manifest); destination.mkdir(parents=True)
    manager.artifact_path(manifest).write_bytes(payload)
    (destination / "manifest.json").write_text(json.dumps(manifest.as_mapping()), encoding="utf-8")
    assert manager.verify(manifest)
    assert manager.find_tier("fast") == manifest


def test_manifest_rejects_noncommercial_and_path_traversal() -> None:
    base = {"model_id": "../bad", "revision": "r1", "url": "https://example.invalid/x", "size": 1, "sha256": "a" * 64, "license": "CC-BY-NC", "attribution": "x", "runtime": "x", "runtime_version": "1", "format": "gguf", "languages": ["en"], "tier": "fast"}
    try: ModelManifest.from_mapping(base)
    except ModelPackageError: pass
    else: raise AssertionError("unsafe manifest accepted")
