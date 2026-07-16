from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOCALES_SOURCE = r"lingo\i18n\locales"
LOCALES_DESTINATION = r"lingo\i18n\locales"


def test_all_windows_build_entrypoints_package_i18n_locales() -> None:
    build_files = (
        PROJECT_ROOT / "Собрать приложение.bat",
        PROJECT_ROOT / "Собрать с обфускацией.bat",
        PROJECT_ROOT / "tools" / "obfuscate.py",
    )

    for build_file in build_files:
        contents = build_file.read_text(encoding="utf-8")
        normalized = contents.replace("/", "\\")
        assert LOCALES_SOURCE in normalized, f"Locale source missing from {build_file.name}"
        assert LOCALES_DESTINATION in normalized, f"Locale destination missing from {build_file.name}"


def test_login_translations_exist_in_every_locale() -> None:
    import json

    expected = {"login.email_label", "login.password_label", "login.login_btn"}
    locale_files = sorted((PROJECT_ROOT / "lingo" / "i18n" / "locales").glob("*.json"))
    assert locale_files

    for locale_file in locale_files:
        translations = json.loads(locale_file.read_text(encoding="utf-8"))
        assert expected <= translations.keys(), f"Login translations missing from {locale_file.name}"
