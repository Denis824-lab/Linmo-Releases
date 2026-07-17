"""Safe release-manifest retrieval and installer hand-off for Lingo."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable

import requests


UPDATE_MANIFEST_URL = "https://lingo-app.ru/updates/beta.json"
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?$")


@dataclass(frozen=True)
class UpdateRelease:
    version: str
    url: str
    sha256: str
    notes: tuple[str, ...]


def current_version() -> str:
    """Return the packaged version, with a reliable development fallback."""
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    try:
        value = (root / "VERSION").read_text(encoding="utf-8").strip()
        if _VERSION_RE.fullmatch(value):
            return value
    except OSError:
        pass
    return "0.0.0-beta.0"


def version_key(value: str) -> tuple[int, int, int, int, int]:
    """Compare stable versions above beta builds with the same numeric base."""
    match = _VERSION_RE.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"Invalid Lingo version: {value!r}")
    major, minor, patch, beta = match.groups()
    return (int(major), int(minor), int(patch), 1 if beta is None else 0, int(beta or 0))


def fetch_update(timeout: float = 5.0) -> UpdateRelease | None:
    """Fetch and validate the public update manifest; network errors stay silent."""
    try:
        response = requests.get(
            UPDATE_MANIFEST_URL,
            timeout=timeout,
            headers={"Accept": "application/json", "User-Agent": f"Lingo/{current_version()}"},
        )
        response.raise_for_status()
        raw: Any = response.json()
        if not isinstance(raw, dict):
            return None
        version = str(raw.get("version", "")).strip()
        url = str(raw.get("url", "")).strip()
        sha256 = str(raw.get("sha256", "")).lower().strip()
        notes = raw.get("notes", [])
        if (
            _VERSION_RE.fullmatch(version) is None
            or not url.startswith("https://github.com/Denis824-lab/Lingo-Releases/releases/download/")
            or re.fullmatch(r"[a-f0-9]{64}", sha256) is None
            or not isinstance(notes, list)
        ):
            return None
        release = UpdateRelease(version, url, sha256, tuple(str(note) for note in notes[:6]))
        return release if version_key(release.version) > version_key(current_version()) else None
    except (OSError, ValueError, requests.RequestException, json.JSONDecodeError):
        return None


def download_installer(release: UpdateRelease, progress: Callable[[int, int], None] | None = None) -> Path:
    """Resume and verify an installer download from the official release CDN."""
    updates_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Lingo" / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    target = updates_dir / f"Lingo-Setup-{release.version}.exe"
    temporary = target.with_suffix(".part")
    try:
        for attempt in range(3):
            received = temporary.stat().st_size if temporary.exists() else 0
            headers = {"User-Agent": "Lingo-Updater"}
            if received:
                headers["Range"] = f"bytes={received}-"
            try:
                with requests.get(release.url, stream=True, timeout=(10, 300), headers=headers) as response:
                    if received and response.status_code == 200:
                        temporary.unlink(missing_ok=True)
                        received = 0
                    response.raise_for_status()
                    content_length = int(response.headers.get("Content-Length", "0") or 0)
                    total = received + content_length if content_length else 0
                    with temporary.open("ab" if received else "wb") as handle:
                        for chunk in response.iter_content(chunk_size=1024 * 256):
                            if not chunk:
                                continue
                            handle.write(chunk)
                            received += len(chunk)
                            if progress is not None:
                                progress(received, total)
                break
            except requests.RequestException:
                if attempt == 2:
                    _download_with_system_curl(release.url, temporary)
                    break
                time.sleep(1.5 * (attempt + 1))

        digest = hashlib.sha256()
        with temporary.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest().lower() != release.sha256:
            raise ValueError("The installer checksum does not match the official release.")
        temporary.replace(target)
        return target
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _download_with_system_curl(url: str, target: Path) -> None:
    """Use Windows' network stack when a local Python TLS chain is blocked."""
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        raise RuntimeError("The secure download failed and system curl is unavailable.")
    target.unlink(missing_ok=True)
    completed = subprocess.run(
        [curl, "--fail", "--location", "--retry", "3", "--retry-all-errors", "--output", str(target), url],
        check=False,
        capture_output=True,
        text=True,
        timeout=900,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        target.unlink(missing_ok=True)
        detail = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(f"System download failed: {detail or completed.returncode}")


def launch_installer_after_exit(installer: Path) -> None:
    """Start the verified Inno Setup package without shell command parsing."""
    if not installer.is_file():
        raise FileNotFoundError(installer)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        [str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
        close_fds=True,
        creationflags=flags,
    )
