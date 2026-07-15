from lingo.core.updates import version_key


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
