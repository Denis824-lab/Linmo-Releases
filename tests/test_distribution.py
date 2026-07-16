from __future__ import annotations

from lingo.config import distribution


def test_direct_distribution_is_the_safe_default(monkeypatch) -> None:
    monkeypatch.delenv("LINGO_DISTRIBUTION_CHANNEL", raising=False)
    monkeypatch.setattr(distribution, "_bundle_roots", lambda: ())

    assert distribution.distribution_channel() == "direct"
    assert distribution.is_store_distribution() is False


def test_store_distribution_can_be_selected_for_package_qa(monkeypatch) -> None:
    monkeypatch.setenv("LINGO_DISTRIBUTION_CHANNEL", "store")

    assert distribution.distribution_channel() == "store"
    assert distribution.is_store_distribution() is True
