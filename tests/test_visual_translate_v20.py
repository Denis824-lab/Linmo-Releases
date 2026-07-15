from __future__ import annotations

from lingo.core.translate_providers import GoogleProvider, build_visual_translation_provider


def test_visual_provider_remains_the_zero_cost_google_provider() -> None:
    provider = GoogleProvider()
    assert build_visual_translation_provider(provider) is provider
    assert provider.is_available


def test_free_google_visual_route_contains_only_web_hosts() -> None:
    assert set(GoogleProvider._endpoint_health) == {
        "translate.google.com",
        "translate.google.ru",
        "translate.google.de",
        "translate.google.co.uk",
        "translate.google.ca",
        "translate.google.fr",
    }
