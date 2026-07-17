from lingo.core.updates import fetch_update, version_key


def test_stable_version_is_newer_than_matching_beta() -> None:
    assert version_key("0.1.0") > version_key("0.1.0-beta.99")


def test_newer_beta_is_detected() -> None:
    assert version_key("0.1.0-beta.2") > version_key("0.1.0-beta.1")


def test_invalid_version_is_rejected() -> None:
    try:
        version_key("newest")
    except ValueError:
        return
    raise AssertionError("invalid version was accepted")


def test_manifest_update_is_detected_before_login(monkeypatch) -> None:
    class Response:
        @staticmethod
        def raise_for_status() -> None:
            return None

        @staticmethod
        def json() -> dict:
            return {
                "version": "0.1.0-beta.10",
                "url": "https://github.com/Denis824-lab/Lingo-Releases/releases/download/v0.1.0-beta.10/Lingo-Setup-0.1.0-beta.10.exe",
                "sha256": "a" * 64,
                "notes": ["Google sign-in and updater improvements"],
            }

    monkeypatch.setattr("lingo.core.updates.current_version", lambda: "0.1.0-beta.9")
    monkeypatch.setattr("lingo.core.updates.requests.get", lambda *args, **kwargs: Response())

    release = fetch_update()

    assert release is not None
    assert release.version == "0.1.0-beta.10"
