"""Обфускация кода Lingo через PyArmor.

Запуск:
    python tools/obfuscate.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
DIST_DIR = PROJECT_ROOT / "dist"
BUILD_DIR = PROJECT_ROOT / "build"
OBFUSCATED_DIR = PROJECT_ROOT / "obfuscated"


def check_pyarmor() -> bool:
    """Проверить, установлен ли PyArmor."""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pyarmor", "--version"],
            capture_output=True,
            text=True
        )
        return result.returncode == 0
    except Exception:
        return False


def install_pyarmor() -> None:
    """Установить PyArmor."""
    print("Installing PyArmor...")
    subprocess.run([sys.executable, "-m", "pip", "install", "pyarmor"], check=True)


def obfuscate_code() -> None:
    """Обфусцировать код Lingo."""
    print("Obfuscating Lingo code...")

    if OBFUSCATED_DIR.exists():
        shutil.rmtree(OBFUSCATED_DIR)

    result = subprocess.run(
        [
            sys.executable, "-m", "pyarmor", "gen",
            "-r",
            "--output", str(OBFUSCATED_DIR),
            str(PROJECT_ROOT / "lingo"),
        ],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        print(f"PyArmor error: {result.stderr}")
        sys.exit(1)

    print(f"Code obfuscated to {OBFUSCATED_DIR}")


def build_exe() -> None:
    """Собрать EXE с обфусцированным кодом."""
    print("Building EXE...")

    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)

    main_py = OBFUSCATED_DIR / "__main__.py"
    if not main_py.exists():
        main_py = PROJECT_ROOT / "main.py"

    result = subprocess.run(
        [
            sys.executable, "-m", "PyInstaller",
            "--onefile",
            "--windowed",
            "--name", "Lingo",
            "--distpath", str(DIST_DIR),
            "--workpath", str(BUILD_DIR),
            "--add-data", f"{PROJECT_ROOT / 'assets'};assets",
            "--add-data", f"{PROJECT_ROOT / 'lingo' / 'i18n' / 'locales'};lingo/i18n/locales",
            "--hidden-import", "lingo",
            str(main_py),
        ],
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        print(f"PyInstaller error: {result.stderr}")
        sys.exit(1)

    print(f"EXE built to {DIST_DIR / 'Lingo.exe'}")


def main():
    print("=== Lingo Obfuscation & Build ===\n")

    if not check_pyarmor():
        install_pyarmor()

    obfuscate_code()
    build_exe()

    print("\n=== Build Complete ===")
    print(f"Output: {DIST_DIR / 'Lingo.exe'}")


if __name__ == "__main__":
    main()
