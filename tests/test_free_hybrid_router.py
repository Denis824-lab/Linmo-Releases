from __future__ import annotations

from lingo.core.local_translation import FastLocalProvider
from lingo.core.translate_providers import BatchTranslationResult, FreeHybridTranslationRouter, TranslationProvider


class _Google(TranslationProvider):
    name = "Google"
    is_available = True
    def __init__(self, values: list[str]) -> None: self.values, self.calls = values, 0
    def translate(self, text, source, target): return self.translate_many([text], source, target).translations[0]
    def translate_many(self, texts, source, target, **_kwargs):
        self.calls += 1
        return BatchTranslationResult(self.values[:len(texts)], backend="google", attempts=[{"endpoint": "google", "elapsed_seconds": 0.01}])


def _local_runner(request: dict, _timeout: float) -> dict:
    return {"items": [{"id": item["id"], "text": "local:" + item["text"]} for item in request["items"]]}


def test_router_uses_local_when_google_is_rate_limited() -> None:
    router = FreeHybridTranslationRouter(_Google([""]), FastLocalProvider(runner=_local_runner))
    result = router.translate_many(["Section 1"], "en", "ru", use_cache=False)
    assert result.translations == ["local:Section 1"]
    assert result.backend == "free_hybrid_local"
    assert result.request_count <= 2


def test_router_keeps_ordered_id_batch_contract() -> None:
    router = FreeHybridTranslationRouter(_Google(["one", "two"]))
    assert router.translate_batch([{"id": "b", "text": "first"}, {"id": "a", "text": "second"}], "en", "ru") == [{"id": "b", "text": "one"}, {"id": "a", "text": "two"}]


def test_router_does_not_send_source_echo_to_local_when_google_is_valid() -> None:
    local = FastLocalProvider(runner=lambda *_args: (_ for _ in ()).throw(AssertionError("local must not run")))
    router = FreeHybridTranslationRouter(_Google(["Перевод"]), local)
    assert router.translate("Source", "en", "ru") == "Перевод"
