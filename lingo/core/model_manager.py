"""Verified, user-controlled local translation package management.

The application never downloads a model merely because a fallback was needed.
An installation is an explicit user action against a manifest that pins the
artifact digest, licence and runtime.  Model binaries are data only; this
module does not unpack or execute downloaded archives.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse


MODEL_ROOT = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Lingo" / "models"
_ALLOWED_FORMATS = frozenset({"gguf", "safetensors", "ct2", "argosmodel", "marian"})
_COMMERCIAL_LICENSE_MARKERS = ("apache-2.0", "mit", "mpl-2.0", "bsd-", "cc-by-4.0")


class ModelPackageError(RuntimeError):
    """A package is malformed, not verified, or is unsafe to activate."""


class DownloadCancelled(ModelPackageError):
    """Raised after a caller has asked a download to stop."""


@dataclass(frozen=True)
class ModelManifest:
    model_id: str
    revision: str
    url: str
    size: int
    sha256: str
    license: str
    attribution: str
    runtime: str
    runtime_version: str
    format: str
    languages: tuple[str, ...]
    tier: str

    @classmethod
    def from_mapping(cls, raw: dict) -> "ModelManifest":
        required = ("model_id", "revision", "url", "size", "sha256", "license", "attribution", "runtime", "runtime_version", "format", "languages", "tier")
        missing = [key for key in required if key not in raw]
        if missing:
            raise ModelPackageError("Manifest misses: " + ", ".join(missing))
        model_id = str(raw["model_id"])
        if not model_id or any(part in model_id for part in ("..", "/", "\\")):
            raise ModelPackageError("Unsafe model ID")
        digest = str(raw["sha256"]).lower()
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            raise ModelPackageError("Manifest SHA256 must be a 64-character hexadecimal digest")
        parsed = urlparse(str(raw["url"]))
        if parsed.scheme != "https" or not parsed.netloc:
            raise ModelPackageError("Only explicit HTTPS artifact URLs are allowed")
        fmt = str(raw["format"]).lower()
        if fmt not in _ALLOWED_FORMATS:
            raise ModelPackageError("Unsupported model format")
        licence = str(raw["license"]).lower()
        if not any(marker in licence for marker in _COMMERCIAL_LICENSE_MARKERS) or "noncommercial" in licence or "research" in licence:
            raise ModelPackageError("Model licence is not approved for commercial distribution")
        if int(raw["size"]) <= 0:
            raise ModelPackageError("Model size must be positive")
        return cls(
            model_id=model_id, revision=str(raw["revision"]), url=str(raw["url"]), size=int(raw["size"]),
            sha256=digest, license=str(raw["license"]), attribution=str(raw["attribution"]),
            runtime=str(raw["runtime"]), runtime_version=str(raw["runtime_version"]), format=fmt,
            languages=tuple(str(value) for value in raw["languages"]), tier=str(raw["tier"]),
        )

    def as_mapping(self) -> dict:
        data = self.__dict__.copy()
        data["languages"] = list(self.languages)
        return data


class ModelManager:
    """Installs and exposes only verified local model data.

    Runtimes are deliberately outside the download path: an application build
    supplies audited binaries, while a model manifest only selects data.
    """

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) if root else MODEL_ROOT
        self._cancel = threading.Event()

    def storage_info(self) -> dict[str, int]:
        self.root.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(self.root)
        return {"free": usage.free, "total": usage.total}

    def set_root(self, root: Path | str) -> None:
        candidate = Path(root).expanduser().resolve()
        candidate.mkdir(parents=True, exist_ok=True)
        self.root = candidate

    def package_path(self, manifest: ModelManifest) -> Path:
        return self.root / manifest.model_id / manifest.revision

    def list_installed(self) -> list[ModelManifest]:
        if not self.root.exists():
            return []
        installed: list[ModelManifest] = []
        for manifest_path in self.root.glob("*/*/manifest.json"):
            try:
                manifest = ModelManifest.from_mapping(json.loads(manifest_path.read_text(encoding="utf-8")))
                if self.verify(manifest):
                    installed.append(manifest)
            except (OSError, ValueError, ModelPackageError):
                continue
        return installed

    def find_tier(self, tier: str) -> ModelManifest | None:
        candidates = [manifest for manifest in self.list_installed() if manifest.tier == tier]
        return candidates[0] if candidates else None

    def artifact_path(self, manifest: ModelManifest) -> Path:
        return self.package_path(manifest) / f"model.{manifest.format}"

    def verify(self, manifest: ModelManifest) -> bool:
        artifact = self.artifact_path(manifest)
        if not artifact.is_file() or artifact.stat().st_size != manifest.size:
            return False
        digest = hashlib.sha256()
        with artifact.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest() == manifest.sha256

    def cancel_download(self) -> None:
        self._cancel.set()

    def install(
        self,
        manifest: ModelManifest,
        *,
        progress: Callable[[int, int, float], None] | None = None,
        timeout_seconds: float = 30.0,
    ) -> Path:
        """Download one explicitly approved artifact with range resume and atomic activation."""
        import requests

        # A cancellation requested before a worker starts must be observed.
        destination = self.package_path(manifest)
        destination.mkdir(parents=True, exist_ok=True)
        partial = destination / "model.partial"
        artifact = self.artifact_path(manifest)
        if artifact.exists() and self.verify(manifest):
            return artifact
        if artifact.exists():
            artifact.unlink()
        offset = partial.stat().st_size if partial.exists() else 0
        if offset > manifest.size:
            partial.unlink(missing_ok=True)
            offset = 0
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        started = time.monotonic()
        try:
            response = requests.get(manifest.url, headers=headers, stream=True, timeout=timeout_seconds)
            if offset and response.status_code != 206:
                partial.unlink(missing_ok=True)
                return self.install(manifest, progress=progress, timeout_seconds=timeout_seconds)
            response.raise_for_status()
            with partial.open("ab" if offset else "wb") as stream:
                downloaded = offset
                for block in response.iter_content(1024 * 256):
                    if self._cancel.is_set():
                        raise DownloadCancelled("Download cancelled")
                    if not block:
                        continue
                    stream.write(block)
                    downloaded += len(block)
                    if progress:
                        progress(downloaded, manifest.size, downloaded / max(0.001, time.monotonic() - started))
            if partial.stat().st_size != manifest.size:
                raise ModelPackageError("Downloaded artifact size does not match manifest")
            digest = hashlib.sha256(partial.read_bytes()).hexdigest()
            if digest != manifest.sha256:
                raise ModelPackageError("Downloaded artifact SHA256 does not match manifest")
            os.replace(partial, artifact)
            (destination / "manifest.json").write_text(json.dumps(manifest.as_mapping(), ensure_ascii=False, indent=2), encoding="utf-8")
            (destination / "ATTRIBUTION.txt").write_text(manifest.attribution + "\nLicense: " + manifest.license + "\n", encoding="utf-8")
            return artifact
        except Exception:
            # A partial is retained only when it can be resumed safely; malformed
            # or cancelled output is not activated and is never executable.
            if partial.exists() and partial.stat().st_size > manifest.size:
                partial.unlink(missing_ok=True)
            raise

    def remove(self, manifest: ModelManifest) -> None:
        package = self.package_path(manifest)
        if package.exists() and package.is_dir() and package.resolve().is_relative_to(self.root.resolve()):
            shutil.rmtree(package)
