"""Build a Microsoft Store-ready MSIX package from the PyInstaller output.

The Store signs the submitted package after certification.  The default output
is therefore intended exclusively for Partner Center.  An optional local test
signature is available for QA and is never distributed to customers.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Iterable
import zipfile

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DIST_ROOT = PROJECT_ROOT / "dist" / "Lingo"
STORE_ROOT = PROJECT_ROOT / "store"
MANIFEST_TEMPLATE = STORE_ROOT / "AppxManifest.xml.template"
ICON_SOURCE = PROJECT_ROOT / "assets" / "Icon.svg"
LOGO_SOURCE = PROJECT_ROOT / "assets" / "Logo.svg"
STAGING_ROOT = PROJECT_ROOT / "build" / "store-msix"
RELEASE_ROOT = PROJECT_ROOT / "release" / "store"
PACKAGE_NAME = "Lingo-Translator"
PUBLISHER = "CN=ACB99CDB-8976-4F61-B10E-0FC020EB17EE"
VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?$")


def _run(command: list[str]) -> None:
    print("+", subprocess.list2cmdline(command))
    subprocess.run(command, check=True)


def _windows_sdk_tools(tool_name: str) -> Iterable[Path]:
    kits_root = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    if not kits_root.is_dir():
        return ()
    # The Lingo package and its PyInstaller executable are x64.  Never prefer
    # the x86 SDK host merely because its path sorts later alphabetically.
    x64_candidates = sorted(kits_root.glob(f"*/x64/{tool_name}"), reverse=True)
    if x64_candidates:
        return x64_candidates
    return sorted(kits_root.glob(f"*/x86/{tool_name}"), reverse=True)


def _require_tool(tool_name: str) -> Path:
    candidates = list(_windows_sdk_tools(tool_name))
    if candidates:
        return candidates[0]
    raise RuntimeError(
        f"{tool_name} не найден. Установите Windows 10/11 SDK с компонентом "
        "MSIX Packaging Tools, затем повторите сборку."
    )


def _msix_version(release_version: str) -> str:
    match = VERSION_PATTERN.fullmatch(release_version.strip())
    if match is None:
        raise ValueError(f"Некорректная версия в VERSION: {release_version!r}")
    major_text, minor_text, patch_text, beta_text = match.groups()
    major, minor, patch = int(major_text), int(minor_text), int(patch_text)
    beta = int(beta_text) if beta_text is not None else None
    # A stable release with the same semantic version must supersede all of
    # its beta builds.  MSIX compares all four numeric components.
    revision = beta if beta is not None else 65535
    if any(value > 65535 for value in (major, minor, patch, revision)):
        raise ValueError("Каждая часть MSIX-версии должна быть не больше 65535.")
    return f"{major}.{minor}.{patch}.{revision}"


def _clean_directory(directory: Path) -> None:
    allowed_roots = (PROJECT_ROOT / "build", PROJECT_ROOT / "release")
    resolved = directory.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in allowed_roots):
        raise RuntimeError(f"Небезопасный путь очистки: {directory}")
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True, exist_ok=True)


def _make_logo(source: Path, target: Path, size: tuple[int, int]) -> None:
    renderer = QSvgRenderer(str(source))
    if not renderer.isValid():
        raise RuntimeError(f"Invalid SVG resource: {source}")
    view_box = renderer.viewBoxF()
    if view_box.width() <= 0 or view_box.height() <= 0:
        raise RuntimeError(f"SVG has no valid viewBox: {source}")

    width, height = size
    canvas = QImage(width, height, QImage.Format.Format_RGBA8888)
    canvas.fill(Qt.GlobalColor.transparent)
    scale = min(width / view_box.width(), height / view_box.height())
    render_width = view_box.width() * scale
    render_height = view_box.height() * scale
    painter = QPainter(canvas)
    try:
        renderer.render(
            painter,
            QRectF((width - render_width) / 2, (height - render_height) / 2, render_width, render_height),
        )
    finally:
        painter.end()
    if not canvas.save(str(target), "PNG"):
        raise RuntimeError(f"Unable to save generated asset: {target}")


def _prepare_staging(package_version: str) -> None:
    if not (DIST_ROOT / "Lingo.exe").is_file():
        raise RuntimeError(
            "Не найдена PyInstaller-сборка dist\\Lingo\\Lingo.exe. "
            "Сначала запустите «Собрать приложение.bat»."
        )
    if not ICON_SOURCE.is_file() or not LOGO_SOURCE.is_file():
        raise RuntimeError(f"Не найдена иконка приложения: {ICON_SOURCE}")

    _clean_directory(STAGING_ROOT)
    shutil.copytree(DIST_ROOT, STAGING_ROOT, dirs_exist_ok=True)

    # ``python-docx`` ships an unpacked copy of its default document next to
    # the actual ``default.docx`` used at runtime.  The unpacked copy contains
    # ``[Content_Types].xml``; square brackets are not a valid MSIX path.
    # Keeping it would make MakeAppx reject the entire package, while removing
    # it is safe because python-docx loads only templates/default.docx.
    unpacked_docx_template = STAGING_ROOT / "_internal" / "docx" / "templates" / "default-docx-template"
    if unpacked_docx_template.exists():
        shutil.rmtree(unpacked_docx_template)
    (STAGING_ROOT / "DISTRIBUTION_CHANNEL").write_text("store\n", encoding="utf-8")

    manifest = MANIFEST_TEMPLATE.read_text(encoding="utf-8")
    (STAGING_ROOT / "AppxManifest.xml").write_text(
        manifest.replace("{{PACKAGE_VERSION}}", package_version), encoding="utf-8"
    )

    assets = STAGING_ROOT / "Assets"
    assets.mkdir(exist_ok=True)
    for name, size in {
        "StoreLogo.png": (50, 50),
        "Square44x44Logo.png": (44, 44),
        "Square71x71Logo.png": (71, 71),
        "Square150x150Logo.png": (150, 150),
        "Square310x310Logo.png": (310, 310),
        "Wide310x150Logo.png": (310, 150),
    }.items():
        _make_logo(LOGO_SOURCE if name.startswith("Wide") else ICON_SOURCE, assets / name, size)


def _create_signing_certificate() -> str:
    command = (
        "$cert = New-SelfSignedCertificate "
        f"-Type CodeSigningCert -Subject '{PUBLISHER}' "
        "-KeyUsage DigitalSignature -CertStoreLocation 'Cert:\\CurrentUser\\My' "
        "-NotAfter (Get-Date).AddMonths(12); "
        "$cert.Thumbprint"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    thumbprint = completed.stdout.strip().splitlines()[-1].strip()
    if not re.fullmatch(r"[A-Fa-f0-9]{40}", thumbprint):
        raise RuntimeError("Не удалось создать локальный сертификат подписи MSIX.")
    return thumbprint


def _create_upload_archive(package: Path) -> Path:
    """Create the preferred Partner Center upload container without symbols."""
    upload = package.with_suffix(".msixupload")
    with zipfile.ZipFile(upload, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(package, arcname=package.name)
    return upload


def build(*, sign_for_local_test: bool = False) -> Path:
    release_version = (PROJECT_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    package_version = _msix_version(release_version)
    makeappx = _require_tool("MakeAppx.exe")
    signtool = _require_tool("signtool.exe") if sign_for_local_test else None

    _prepare_staging(package_version)
    _clean_directory(RELEASE_ROOT)
    package = RELEASE_ROOT / f"{PACKAGE_NAME}_{package_version}_x64.msix"
    _run([str(makeappx), "pack", "/d", str(STAGING_ROOT), "/p", str(package), "/o"])

    if signtool is not None:
        thumbprint = _create_signing_certificate()
        _run([
            str(signtool), "sign", "/fd", "SHA256", "/sha1", thumbprint,
            "/s", "My", str(package),
        ])

    upload = _create_upload_archive(package)
    print(f"\nГотов Store-пакет: {package}")
    print(f"Готов файл для Partner Center: {upload}")
    print("Загрузите .msixupload в Partner Center. Не распространяйте эти файлы напрямую с сайта.")
    return upload


def main() -> int:
    parser = argparse.ArgumentParser(description="Сборка MSIX-пакета для Microsoft Store.")
    parser.add_argument(
        "--sign-for-local-test",
        action="store_true",
        help="Подписать пакет самоподписанным сертификатом только для локального QA.",
    )
    args = parser.parse_args()
    try:
        build(sign_for_local_test=args.sign_for_local_test)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"[Ошибка] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
