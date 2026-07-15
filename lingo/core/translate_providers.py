"""Абстракция поставщика перевода.

Реализации:
  - GoogleProvider   — бесплатный Google Translate (deep-translator) с кэшем и retry.
  - DeepLProvider    — DeepL API (Premium).
  - OpenAIProvider   — OpenAI GPT (Premium).
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

def _get_config():
    try:
        try:
            from lingo.config import secrets as cfg
        except ImportError:
            from lingo.config import secrets_example as cfg
        return cfg
    except Exception:
        return None


class _TranslationCache:
    """Дисковый кэш переводов."""

    def __init__(self):
        self._path = os.path.join(
            os.environ.get("LOCALAPPDATA", ""), "Lingo", "translation_cache.json"
        )
        self._data: dict[str, str] = {}
        self._load()

    def _load(self):
        if os.path.exists(self._path):
            try:
                with open(self._path, "r", encoding="utf-8") as f:
                    self._data = json.load(f)
            except Exception:
                self._data = {}

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(self._path, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False)
        except Exception:
            pass

    def get(self, text: str, source: str, target: str, namespace: str = "") -> str | None:
        key = self._key(text, source, target, namespace)
        return self._data.get(key)

    def put(self, text: str, source: str, target: str, translated: str, namespace: str = ""):
        key = self._key(text, source, target, namespace)
        self._data[key] = translated
        if len(self._data) > 10000:
            keys = list(self._data.keys())
            for k in keys[:2000]:
                del self._data[k]
        self._save()

    def put_many(self, items: list[tuple[str, str, str, str]]) -> None:
        if not items:
            return
        for text, source, target, translated in items:
            self._data[self._key(text, source, target)] = translated
        if len(self._data) > 10000:
            for key in list(self._data.keys())[:2000]:
                del self._data[key]
        self._save()

    @staticmethod
    def _key(text: str, source: str, target: str, namespace: str = "") -> str:
        h = hashlib.md5(f"{namespace}:{source}:{target}:{text}".encode()).hexdigest()
        return h


_cache = _TranslationCache()
_PROVIDER_ERROR_PATTERNS = [
    re.compile(r"query length limit exceeded", re.I),
    re.compile(r"max allowed query", re.I),
    re.compile(r"too many requests", re.I),
    re.compile(r"rate limit", re.I),
    re.compile(r"access denied", re.I),
    re.compile(r"invalid api key", re.I),
    re.compile(r"service unavailable", re.I),
]


def _looks_like_provider_error(text: str) -> bool:
    normalized = (text or "").strip()
    if not normalized:
        return False
    return any(pattern.search(normalized) for pattern in _PROVIDER_ERROR_PATTERNS)


@dataclass
class BatchTranslationResult:
    """Ordered translation result with performance diagnostics."""

    translations: list[str]
    request_count: int = 0
    cache_hits: int = 0
    timed_out: bool = False
    errors: dict[int, str] = field(default_factory=dict)
    backend: str = ""
    attempts: list[dict[str, object]] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    retry_after_seconds: float = 0.0


class TranslationProvider(ABC):
    """Базовый интерфейс поставщика перевода."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Человеко-читаемое имя (для UI)."""

    @property
    @abstractmethod
    def is_available(self) -> bool:
        """Доступен ли провайдер прямо сейчас (без API-ключа и т.д.)."""

    @abstractmethod
    def translate(self, text: str, source: str, target: str) -> str:
        """Перевести текст. source может быть 'auto'."""


    def translate_many(
        self,
        texts: list[str],
        source: str,
        target: str,
        *,
        timeout_seconds: float = 2.5,
        max_chars: int = 4000,
        max_requests: int = 2,
        use_cache: bool = True,
    ) -> BatchTranslationResult:
        translations: list[str] = []
        errors: dict[int, str] = {}
        started = time.perf_counter()
        for index, text in enumerate(texts):
            if index >= max_requests or time.perf_counter() - started >= timeout_seconds:
                errors[index] = "translation_deadline"
                translations.append("")
                continue
            try:
                translations.append(self.translate(text, source, target))
            except Exception as exc:
                translations.append("")
                errors[index] = str(exc) or "provider_unavailable"
        return BatchTranslationResult(
            translations=translations,
            request_count=min(len(texts), max_requests),
            timed_out="translation_deadline" in errors.values(),
            errors=errors,
        )

    def warm_up(self, timeout_seconds: float = 1.5) -> bool:
        """Prepare optional network resources without translating user text."""
        return True

    def cancel(self) -> None:
        """Best-effort cancellation hook; existing providers remain compatible."""

    def health(self) -> dict[str, object]:
        return {"available": self.is_available, "name": self.name}

    def capabilities(self) -> dict[str, object]:
        return {"batch": True, "local": False, "premium": False}

    def translate_batch(
        self, items: list[dict[str, str]], source: str, target: str, context: dict | None = None
    ) -> list[dict[str, str]]:
        """Stable-ID batch contract layered over the historic ``translate_many`` API."""
        texts = [str(item.get("text", "")) for item in items]
        result = self.translate_many(texts, source, target)
        return [
            {"id": str(item.get("id", index)), "text": result.translations[index] if index < len(result.translations) else ""}
            for index, item in enumerate(items)
        ]


class GoogleProvider(TranslationProvider):
    """Бесплатный Google Translate через прямой HTTP (без deep-translator)."""

    _CHUNK_LIMIT = 4500
    _MYMEMORY_CHUNK_LIMIT = 450
    _COOLDOWN_SECONDS = 60
    _google_cooldown_until: float = 0
    _session = None
    _session_lock = threading.Lock()
    _request_state = threading.local()
    _warmup_lock = threading.Lock()
    _warmed_until: float = 0.0
    _endpoint_lock = threading.Lock()
    _endpoint_health: dict[str, dict[str, float | str]] = {
        "translate.google.com": {"cooldown_until": 0.0, "latency": 1.2, "last_error": ""},
        "translate.google.ru": {"cooldown_until": 0.0, "latency": 1.4, "last_error": ""},
        "translate.google.de": {"cooldown_until": 0.0, "latency": 1.6, "last_error": ""},
        "translate.google.co.uk": {"cooldown_until": 0.0, "latency": 1.7, "last_error": ""},
        "translate.google.ca": {"cooldown_until": 0.0, "latency": 1.8, "last_error": ""},
        "translate.google.fr": {"cooldown_until": 0.0, "latency": 1.9, "last_error": ""},
    }
    # These are deliberately small, source-aware corrections for labels that
    # Google can translate inconsistently between document and UI contexts.
    # They are applied only to standalone labels, never to prose.
    _UI_DOCUMENT_GLOSSARY: dict[str, dict[str, str]] = {
        "ru": {
            "article": "Статья",
            "section": "Раздел",
            "file": "Файл",
            "edit": "Правка",
            "view": "Вид",
            "settings": "Настройки",
            "save": "Сохранить",
            "cancel": "Отмена",
            "accessibility": "Доступность",
            "documents": "Документы",
        },
    }

    def warm_up(self, timeout_seconds: float = 1.5) -> bool:
        """Warm the shared TLS/keep-alive session without sending source text."""
        if time.monotonic() < self._warmed_until:
            return True
        import requests

        with self._warmup_lock:
            if time.monotonic() < self._warmed_until:
                return True
            deadline = time.perf_counter() + max(0.2, float(timeout_seconds))
            for host in self._ordered_direct_hosts():
                remaining = deadline - time.perf_counter()
                if remaining <= 0.05:
                    break
                started = time.perf_counter()
                try:
                    response = self._http_session(requests).get(
                        f"https://{host}/m",
                        timeout=remaining,
                    )
                    elapsed = time.perf_counter() - started
                    if response.status_code < 400:
                        self._record_endpoint_result(host, elapsed, "")
                        self._warmed_until = time.monotonic() + 120.0
                        return True
                    self._record_endpoint_result(host, elapsed, f"http_{response.status_code}")
                except requests.Timeout:
                    self._record_endpoint_result(host, time.perf_counter() - started, "direct_timeout")
                except Exception:
                    self._record_endpoint_result(host, time.perf_counter() - started, "provider_unavailable")
        return False

    @classmethod
    def _ordered_direct_hosts(cls) -> list[str]:
        now = time.monotonic()
        with cls._endpoint_lock:
            healthy = [
                (host, data)
                for host, data in cls._endpoint_health.items()
                if float(data.get("cooldown_until", 0.0)) <= now
            ]
            if not healthy:
                healthy = list(cls._endpoint_health.items())
            return [host for host, _ in sorted(healthy, key=lambda item: float(item[1].get("latency", 9.0)))]

    @classmethod
    def _record_endpoint_result(cls, host: str, elapsed: float, error: str) -> None:
        with cls._endpoint_lock:
            state = cls._endpoint_health.setdefault(host, {"cooldown_until": 0.0, "latency": 1.5, "last_error": ""})
            if error == "rate_limited":
                state["cooldown_until"] = time.monotonic() + 60.0
            elif error == "direct_timeout":
                state["cooldown_until"] = time.monotonic() + 15.0
            elif not error:
                old = float(state.get("latency", elapsed))
                state["latency"] = old * 0.65 + max(0.01, elapsed) * 0.35
                state["cooldown_until"] = 0.0
            state["last_error"] = error

    @property
    def name(self) -> str:
        return "Google"

    @property
    def is_available(self) -> bool:
        return True

    @classmethod
    def _http_session(cls, requests_module):
        """Reuse one keep-alive connection for sequential OCR packets."""
        with cls._session_lock:
            if cls._session is None:
                session = requests_module.Session()
                session.headers.update({
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
                    "Accept": "application/json,text/plain,*/*",
                    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
                })
                cls._session = session
            return cls._session

    def translate(self, text: str, source: str, target: str) -> str:
        if not text or not text.strip():
            return ""

        from lingo.core.logging import get_logger
        logger = get_logger("core.translate_providers")

        cached = _cache.get(text, source, target)
        if cached is not None and not _looks_like_provider_error(cached):
            return self._apply_ui_document_glossary(text, cached, target)

        chunks = self._split(text)
        out: list[str] = []

        for chunk in chunks:
            if not chunk.strip():
                out.append(chunk)
                continue
            translated = self._translate_direct(chunk, source, target, logger)
            out.append(translated)

        result = self._apply_ui_document_glossary(text, "\n".join(out), target)
        if result.strip() and not _looks_like_provider_error(result):
            _cache.put(text, source, target, result)
        return result

    @staticmethod
    def _batch_marker(index: int) -> tuple[str, str]:
        return f"[[LNG{index:04d}]]", f"[[END{index:04d}]]"

    @classmethod
    def _parse_batch_response(cls, response: str) -> dict[int, str]:
        parsed: dict[int, str] = {}
        pattern = re.compile(
            r"\[\[\s*LNG(\d{4})\s*\]\]\s*(.*?)\s*\[\[\s*END\1\s*\]\]",
            re.DOTALL | re.IGNORECASE,
        )
        for match in pattern.finditer(response or ""):
            parsed[int(match.group(1))] = match.group(2).strip()
        return parsed

    def translate_many(
        self,
        texts: list[str],
        source: str,
        target: str,
        *,
        timeout_seconds: float = 2.5,
        max_chars: int = 4000,
        max_requests: int = 2,
        use_cache: bool = True,
    ) -> BatchTranslationResult:
        if not texts:
            return BatchTranslationResult([])
        from lingo.core.logging import get_logger
        logger = get_logger("core.translate_providers")

        translations = [""] * len(texts)
        errors: dict[int, str] = {}
        cache_hits = 0
        cache_updates: list[tuple[str, str, str, str]] = []
        pending: list[int] = []
        for index, text in enumerate(texts):
            cached = _cache.get(text, source, target) if use_cache else None
            if cached and not _looks_like_provider_error(cached):
                translations[index] = self._apply_ui_document_glossary(text, cached, target)
                cache_hits += 1
            else:
                pending.append(index)

        packets: list[list[int]] = []
        packet: list[int] = []
        packet_length = 0
        for index in pending:
            start, end = self._batch_marker(index)
            item_length = len(start) + len(end) + len(texts[index]) + 4
            if packet and packet_length + item_length > max(256, max_chars):
                packets.append(packet)
                packet = []
                packet_length = 0
            packet.append(index)
            packet_length += item_length
        if packet:
            packets.append(packet)

        request_count = 0
        timed_out = False
        attempts: list[dict[str, object]] = []
        started = time.perf_counter()
        for packet_position, packet_indexes in enumerate(packets):
            if request_count >= max_requests:
                errors.update({index: "request_budget_exceeded" for index in packet_indexes})
                continue
            remaining = timeout_seconds - (time.perf_counter() - started)
            if remaining <= 0.05:
                timed_out = True
                errors.update({index: "translation_deadline" for index in packet_indexes})
                continue
            if len(packet_indexes) == 1:
                packed = texts[packet_indexes[0]]
            else:
                blocks: list[str] = []
                for index in packet_indexes:
                    start, end = self._batch_marker(index)
                    blocks.append(f"{start}\n{texts[index]}\n{end}")
                packed = "\n".join(blocks)
            # Reserve a fair share of the image deadline for the next packet.
            # Previously the first (large) OCR packet could consume the entire
            # 3.5s visual deadline, leaving valid regions in packet two marked
            # ``translation_deadline`` without any request being attempted.
            packets_left = len(packets) - packet_position
            requests_left = max(1, max_requests - request_count)
            slots_left = min(packets_left, requests_left)
            packet_timeout = max(0.05, remaining / slots_left)
            self._begin_request_tracking(max_requests - request_count)
            direct_error = ""
            try:
                response = self._translate_direct(
                    packed,
                    source,
                    target,
                    logger,
                    timeout_seconds=packet_timeout,
                    allow_fallback=False,
                )
            except Exception as exc:
                response = ""
                direct_error = str(exc) or "provider_unavailable"
            tracking = self._end_request_tracking()
            attempts.extend(list(tracking.get("attempts", []) or []))
            request_count += max(1, int(tracking["count"]))
            direct_error = direct_error or str(tracking["error"] or "")
            if not response or _looks_like_provider_error(response):
                reason = direct_error or "provider_unavailable"
                errors.update({index: reason for index in packet_indexes})
                continue
            parsed = (
                {packet_indexes[0]: response}
                if len(packet_indexes) == 1
                else self._parse_batch_response(response)
            )
            for index in packet_indexes:
                value = (parsed.get(index, "") or "").strip()
                if not value:
                    errors[index] = "batch_marker_missing"
                    continue
                value = self._apply_ui_document_glossary(texts[index], value, target)
                translations[index] = value
                if use_cache and not _looks_like_provider_error(value):
                    cache_updates.append((texts[index], source, target, value))

        _cache.put_many(cache_updates)

        return BatchTranslationResult(
            translations=translations,
            request_count=request_count,
            cache_hits=cache_hits,
            timed_out=timed_out or "direct_timeout" in errors.values(),
            errors=errors,
            backend="direct_google",
            attempts=attempts,
            elapsed_seconds=time.perf_counter() - started,
            retry_after_seconds=60.0 if "provider_rate_limited" in errors.values() else 0.0,
        )

    @classmethod
    def _begin_request_tracking(cls, budget: int) -> None:
        cls._request_state.active = True
        cls._request_state.count = 0
        cls._request_state.budget = max(1, int(budget))
        cls._request_state.error = ""
        cls._request_state.attempts = []

    @classmethod
    def _track_network_request(cls) -> bool:
        if not getattr(cls._request_state, "active", False):
            cls._begin_request_tracking(2)
            cls._request_state.owned_by_direct = True
        count = int(getattr(cls._request_state, "count", 0))
        budget = int(getattr(cls._request_state, "budget", 1))
        if count >= budget:
            return False
        cls._request_state.count = count + 1
        return True

    @classmethod
    def _tracked_requests_remaining(cls) -> int:
        budget = int(getattr(cls._request_state, "budget", 1))
        count = int(getattr(cls._request_state, "count", 0))
        return max(0, budget - count)

    @classmethod
    def _set_request_error(cls, reason: str) -> None:
        cls._request_state.error = reason

    @classmethod
    def _end_request_tracking(cls) -> dict[str, object]:
        attempts = list(getattr(cls._request_state, "attempts", []) or [])
        result = {
            "count": int(getattr(cls._request_state, "count", 0)),
            "error": str(getattr(cls._request_state, "error", "") or ""),
            "attempts": attempts,
        }
        cls._request_state.completed_attempts = attempts
        cls._request_state.active = False
        cls._request_state.owned_by_direct = False
        return result

    @classmethod
    def _apply_ui_document_glossary(cls, source_text: str, translated_text: str, target: str) -> str:
        """Fix stable UI/document labels after a free-provider response.

        The input and output retain newline paragraph boundaries, so labels on
        separate OCR lines can be corrected without interfering with sentence
        translation or line-mirror rendering.
        """
        glossary = cls._UI_DOCUMENT_GLOSSARY.get((target or "").lower())
        if not glossary or not translated_text:
            return translated_text

        source_lines = source_text.splitlines() or [source_text]
        translated_lines = translated_text.splitlines() or [translated_text]
        if len(source_lines) != len(translated_lines):
            return cls._replace_standalone_glossary_label(source_text, translated_text, glossary)

        return "\n".join(
            cls._replace_standalone_glossary_label(source_line, translated_line, glossary)
            for source_line, translated_line in zip(source_lines, translated_lines)
        )

    @staticmethod
    def _replace_standalone_glossary_label(source_line: str, translated_line: str, glossary: dict[str, str]) -> str:
        match = re.fullmatch(r"\s*([A-Za-z]+)([.:]?)(?:\s*([IVXLCDM]+)([.:]?))?\s*", source_line)
        if not match:
            return translated_line
        replacement = glossary.get(match.group(1).casefold())
        if replacement is None:
            return translated_line
        punctuation = match.group(2)
        suffix = match.group(3)
        suffix_punctuation = match.group(4) or ""
        return f"{replacement}{punctuation}{' ' + suffix if suffix else ''}{suffix_punctuation}"

    def _translate_direct(
        self,
        text: str,
        source: str,
        target: str,
        logger,
        timeout_seconds: float = 8.0,
        allow_fallback: bool = True,
    ) -> str:
        import requests

        owns_tracking = not getattr(self._request_state, "active", False)
        if owns_tracking:
            self._begin_request_tracking(2)

        deadline = time.perf_counter() + max(0.05, timeout_seconds)
        sl = source if source != "auto" else "auto"
        endpoints = [
            (host, f"https://{host}/m", {"sl": sl, "tl": target, "q": text})
            for host in self._ordered_direct_hosts()
        ]

        last_error = "provider_unavailable"
        try:
            session = self._http_session(requests)
            for endpoint_name, url, params in endpoints:
                remaining = deadline - time.perf_counter()
                if remaining <= 0.05:
                    last_error = "translation_deadline"
                    break
                if not self._track_network_request():
                    if last_error not in {"provider_rate_limited", "direct_timeout", "invalid_response"}:
                        last_error = "request_budget_exceeded"
                    break
                attempt_started = time.perf_counter()
                try:
                    request_timeout = max(0.05, remaining)
                    resp = session.get(url, params=params, timeout=request_timeout)
                    elapsed = time.perf_counter() - attempt_started
                    if resp.status_code == 429:
                        last_error = "provider_rate_limited"
                        self._record_endpoint_result(endpoint_name, elapsed, "rate_limited")
                        self._request_state.attempts.append({"backend": "direct_google", "endpoint": endpoint_name, "elapsed_seconds": elapsed, "reason": "rate_limited"})
                        logger.warning("Google mobile endpoint %s HTTP 429", endpoint_name)
                        continue
                    if resp.status_code >= 400:
                        last_error = "invalid_response"
                        self._record_endpoint_result(endpoint_name, elapsed, last_error)
                        self._request_state.attempts.append({"backend": "direct_google", "endpoint": endpoint_name, "elapsed_seconds": elapsed, "reason": f"http_{resp.status_code}"})
                        logger.warning("Google %s endpoint HTTP %s", endpoint_name, resp.status_code)
                        continue
                    translated = self._extract_google_mobile_translation(resp.text)
                    if translated and not _looks_like_provider_error(translated):
                        self._record_endpoint_result(endpoint_name, elapsed, "")
                        self._request_state.attempts.append({"backend": "direct_google", "endpoint": endpoint_name, "elapsed_seconds": elapsed, "reason": "success"})
                        self._set_request_error("")
                        return translated
                    last_error = "invalid_response"
                    self._record_endpoint_result(endpoint_name, elapsed, last_error)
                    self._request_state.attempts.append({"backend": "direct_google", "endpoint": endpoint_name, "elapsed_seconds": elapsed, "reason": last_error})
                except requests.Timeout:
                    elapsed = time.perf_counter() - attempt_started
                    last_error = "direct_timeout"
                    self._record_endpoint_result(endpoint_name, elapsed, last_error)
                    self._request_state.attempts.append({"backend": "direct_google", "endpoint": endpoint_name, "elapsed_seconds": elapsed, "reason": last_error})
                    logger.warning("Google %s endpoint timed out", endpoint_name)
                except Exception as exc:
                    elapsed = time.perf_counter() - attempt_started
                    last_error = "provider_unavailable"
                    self._record_endpoint_result(endpoint_name, elapsed, last_error)
                    self._request_state.attempts.append({"backend": "direct_google", "endpoint": endpoint_name, "elapsed_seconds": elapsed, "reason": last_error})
                    logger.warning("Google %s endpoint error: %s", endpoint_name, exc)
            self._set_request_error(last_error)
        finally:
            if owns_tracking:
                self._end_request_tracking()

        return (self._translate_mymemory(text, source, target, logger) or text) if allow_fallback else ""

    @staticmethod
    def _extract_google_translation(data: object) -> str:
        """Read both GTX and Chrome endpoint response shapes safely."""
        if not isinstance(data, list) or not data:
            return ""
        payload = data[0]
        if isinstance(payload, str):
            return payload.strip()
        if not isinstance(payload, list):
            return ""
        if payload and all(isinstance(item, str) for item in payload):
            return "".join(payload).strip()
        parts: list[str] = []
        for item in payload:
            if isinstance(item, list) and item and isinstance(item[0], str):
                parts.append(item[0])
        return "".join(parts).strip()

    @staticmethod
    def _extract_google_mobile_translation(page: str) -> str:
        match = re.search(
            r'<div[^>]+class=["\'][^"\']*result-container[^"\']*["\'][^>]*>(.*?)</div>',
            page or "",
            re.DOTALL | re.IGNORECASE,
        )
        if not match:
            return ""
        without_tags = re.sub(r"<[^>]+>", "", match.group(1))
        return html.unescape(without_tags).strip()

    def _translate_mymemory(self, text: str, source: str, target: str, logger) -> str:
        """Бесплатный fallback через MyMemory API (без ключа)."""
        import requests

        lang_map = {"auto": "en", "ru": "ru", "en": "en", "de": "de", "fr": "fr",
                     "es": "es", "zh": "zh-CN", "ja": "ja", "ko": "ko", "pt": "pt", "it": "it"}
        src = lang_map.get(source, "en")
        tgt = lang_map.get(target, "ru")

        chunks = self._split(text, limit=self._MYMEMORY_CHUNK_LIMIT)
        translated_chunks: list[str] = []
        try:
            for chunk in chunks:
                if not chunk.strip():
                    translated_chunks.append(chunk)
                    continue
                resp = requests.get(
                    "https://api.mymemory.translated.net/get",
                    params={"q": chunk[: self._MYMEMORY_CHUNK_LIMIT], "langpair": f"{src}|{tgt}"},
                    timeout=15,
                )
                data = resp.json()
                translated = data.get("responseData", {}).get("translatedText", "")
                if _looks_like_provider_error(translated):
                    logger.warning("MyMemory returned service error text: %s", translated)
                    return ""
                if translated and translated.lower() != chunk.lower():
                    translated_chunks.append(translated)
                else:
                    return ""
        except Exception as e:
            logger.warning("MyMemory failed: %s", e)

        return "\n".join(translated_chunks).strip()

    def _split(self, text: str, limit: int | None = None) -> list[str]:
        limit = limit or self._CHUNK_LIMIT
        chunks: list[str] = []
        current = ""
        for line in text.split("\n"):
            while len(line) > limit:
                if current:
                    chunks.append(current)
                    current = ""
                chunks.append(line[:limit])
                line = line[limit:]
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) > limit:
                if current:
                    chunks.append(current)
                    current = line
                else:
                    chunks.append(line[:limit])
                    current = line[limit:]
            else:
                current = candidate
        if current:
            chunks.append(current)
        return chunks


def build_visual_translation_provider(provider: TranslationProvider) -> TranslationProvider:
    """Visual translation uses the same zero-cost provider selected by the app."""
    return provider


class DeepLProvider(TranslationProvider):
    """DeepL API (Premium)."""

    _API_URL_FREE = "https://api-free.deepl.com/v2/translate"
    _API_URL_PRO = "https://api.deepl.com/v2/translate"
    _CHUNK_LIMIT = 500000

    def __init__(self) -> None:
        self._api_key = ""
        cfg = _get_config()
        if cfg:
            self._api_key = getattr(cfg, "DEEPL_API_KEY", "")

    @property
    def name(self) -> str:
        return "DeepL"

    @property
    def is_available(self) -> bool:
        return bool(self._api_key)

    def translate(self, text: str, source: str, target: str) -> str:
        if not text or not text.strip():
            return ""
        if not self._api_key:
            raise RuntimeError("DeepL API key не задан. Добавьте DEEPL_API_KEY в secrets.py.")

        import requests
        from lingo.core.logging import get_logger
        logger = get_logger("core.translate_providers")
        logger.debug("DeepLProvider: перевод %s -> %s (%d символов)", source, target, len(text))

        url = self._API_URL_FREE if self._api_key.endswith(":fx") else self._API_URL_PRO
        if not self._api_key.endswith(":fx"):
            url = self._API_URL_FREE

        payload = {
            "text": [text],
            "target_lang": target.upper(),
        }
        if source and source != "auto":
            payload["source_lang"] = source.upper()

        headers = {
            "Authorization": f"DeepL-Auth-Key {self._api_key}",
            "Content-Type": "application/json",
        }

        resp = requests.post(url, json=payload, headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        translations = data.get("translations", [])
        return translations[0]["text"] if translations else ""

    def translate_many(
        self,
        texts: list[str],
        source: str,
        target: str,
        *,
        timeout_seconds: float = 2.5,
        max_chars: int = 4000,
        max_requests: int = 2,
        use_cache: bool = True,
    ) -> BatchTranslationResult:
        if not texts:
            return BatchTranslationResult([])
        if not self._api_key:
            return BatchTranslationResult(
                [""] * len(texts),
                errors={index: "api_key_missing" for index in range(len(texts))},
            )
        import requests

        output = [""] * len(texts)
        errors: dict[int, str] = {}
        packets: list[list[int]] = []
        current: list[int] = []
        current_size = 0
        for index, text in enumerate(texts):
            if current and current_size + len(text) > max_chars:
                packets.append(current)
                current, current_size = [], 0
            current.append(index)
            current_size += len(text)
        if current:
            packets.append(current)

        started = time.perf_counter()
        request_count = 0
        url = self._API_URL_FREE if self._api_key.endswith(":fx") else self._API_URL_PRO
        headers = {"Authorization": f"DeepL-Auth-Key {self._api_key}", "Content-Type": "application/json"}
        for packet in packets:
            remaining = timeout_seconds - (time.perf_counter() - started)
            if request_count >= max_requests or remaining <= 0.05:
                errors.update({index: "translation_deadline" for index in packet})
                continue
            payload: dict[str, object] = {
                "text": [texts[index] for index in packet],
                "target_lang": target.upper(),
            }
            if source and source != "auto":
                payload["source_lang"] = source.upper()
            try:
                request_count += 1
                response = requests.post(url, json=payload, headers=headers, timeout=max(0.05, remaining))
                response.raise_for_status()
                translated = response.json().get("translations", [])
                for offset, index in enumerate(packet):
                    if offset < len(translated):
                        output[index] = str(translated[offset].get("text", ""))
                    if not output[index]:
                        errors[index] = "provider_unavailable"
            except Exception as exc:
                errors.update({index: str(exc) or "provider_unavailable" for index in packet})
        return BatchTranslationResult(
            output,
            request_count=request_count,
            timed_out="translation_deadline" in errors.values(),
            errors=errors,
        )


class OpenAIProvider(TranslationProvider):
    """OpenAI GPT (Premium)."""

    _API_URL = "https://api.openai.com/v1/chat/completions"
    _MODEL = "gpt-4o-mini"

    def __init__(self) -> None:
        self._api_key = ""
        cfg = _get_config()
        if cfg:
            self._api_key = getattr(cfg, "OPENAI_API_KEY", "")

    @property
    def name(self) -> str:
        return "OpenAI"

    @property
    def is_available(self) -> bool:
        return bool(self._api_key)

    def translate(self, text: str, source: str, target: str) -> str:
        if not text or not text.strip():
            return ""
        if not self._api_key:
            raise RuntimeError("OpenAI API key не задан. Добавьте OPENAI_API_KEY в secrets.py.")

        import requests
        from lingo.core.logging import get_logger
        logger = get_logger("core.translate_providers")
        logger.debug("OpenAIProvider: перевод %s -> %s (%d символов)", source, target, len(text))

        lang_hint = f" from {source}" if source and source != "auto" else ""
        system_msg = f"You are a professional translator. Translate the following text{lang_hint} to {target}. Preserve formatting. Output only the translation, no explanations."

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._MODEL,
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": text},
            ],
            "temperature": 0.3,
        }

        resp = requests.post(self._API_URL, json=payload, headers=headers, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices", [])
        return choices[0]["message"]["content"].strip() if choices else ""

    def translate_many(
        self,
        texts: list[str],
        source: str,
        target: str,
        *,
        timeout_seconds: float = 2.5,
        max_chars: int = 4000,
        max_requests: int = 2,
        use_cache: bool = True,
    ) -> BatchTranslationResult:
        if not texts:
            return BatchTranslationResult([])
        if not self._api_key:
            return BatchTranslationResult(
                [""] * len(texts),
                errors={index: "api_key_missing" for index in range(len(texts))},
            )
        import requests

        output = [""] * len(texts)
        errors: dict[int, str] = {}
        packets: list[list[int]] = []
        current: list[int] = []
        current_size = 0
        for index, text in enumerate(texts):
            if current and current_size + len(text) > max_chars:
                packets.append(current)
                current, current_size = [], 0
            current.append(index)
            current_size += len(text)
        if current:
            packets.append(current)

        started = time.perf_counter()
        request_count = 0
        for packet in packets:
            remaining = timeout_seconds - (time.perf_counter() - started)
            if request_count >= max_requests or remaining <= 0.05:
                errors.update({index: "translation_deadline" for index in packet})
                continue
            payload = {
                "model": self._MODEL,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            f"Translate every item to {target}. Preserve order and formatting. "
                            "Return only a JSON object with an 'items' array of translated strings."
                        ),
                    },
                    {"role": "user", "content": json.dumps({"items": [texts[index] for index in packet]}, ensure_ascii=False)},
                ],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            }
            try:
                request_count += 1
                response = requests.post(
                    self._API_URL,
                    headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                    json=payload,
                    timeout=max(0.05, remaining),
                )
                response.raise_for_status()
                choices = response.json().get("choices", [])
                parsed = json.loads(choices[0]["message"]["content"]) if choices else {}
                translated = parsed.get("items", []) if isinstance(parsed, dict) else []
                for offset, index in enumerate(packet):
                    if offset < len(translated):
                        output[index] = str(translated[offset]).strip()
                    if not output[index]:
                        errors[index] = "provider_unavailable"
            except Exception as exc:
                errors.update({index: str(exc) or "provider_unavailable" for index in packet})
        return BatchTranslationResult(
            output,
            request_count=request_count,
            timed_out="translation_deadline" in errors.values(),
            errors=errors,
        )

    def explain_terms(self, terms: list[dict[str, str]], target: str) -> dict[str, str]:
        """Explain selected protected terms in one explicit, user-triggered request."""
        if not terms:
            return {}
        if not self._api_key:
            raise RuntimeError("OpenAI API key не задан.")

        import requests

        compact_terms = [
            {
                "term": str(item.get("term", ""))[:80],
                "context": str(item.get("context", ""))[:220],
            }
            for item in terms[:12]
            if str(item.get("term", "")).strip()
        ]
        payload = {
            "model": self._MODEL,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"Explain each technical term briefly and accurately in {target}. "
                        "Return a JSON object whose keys exactly match the supplied terms and values are "
                        "one or two plain-language sentences. Do not translate brand names or identifiers."
                    ),
                },
                {"role": "user", "content": json.dumps(compact_terms, ensure_ascii=False)},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        response = requests.post(
            self._API_URL,
            headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=45,
        )
        response.raise_for_status()
        choices = response.json().get("choices", [])
        if not choices:
            return {}
        parsed = json.loads(choices[0]["message"]["content"])
        if not isinstance(parsed, dict):
            return {}
        return {str(key): str(value).strip() for key, value in parsed.items() if str(value).strip()}


class FreeHybridTranslationRouter(TranslationProvider):
    """Best-effort Google followed by a verified, user-installed local pack.

    It never selects a premium provider itself.  The router deliberately has a
    small, bounded remote budget: Google is useful but undocumented and cannot
    be the availability guarantee of a commercial desktop product.
    """

    VERSION = "2026-07-13-free-hybrid-v21"

    def __init__(self, google: TranslationProvider | None = None, local: TranslationProvider | None = None, *, glossary_revision: str = "0", soft_deadline_seconds: float = 0.45) -> None:
        self.google = google or GoogleProvider()
        self.local = local
        self._lazy_local = local is None
        self.glossary_revision = glossary_revision
        self.soft_deadline_seconds = soft_deadline_seconds
        self._cancelled = threading.Event()
        self._last_health: dict[str, object] = {}

    @property
    def name(self) -> str:
        return "Free Hybrid"

    @property
    def is_available(self) -> bool:
        local = self._local_provider()
        return bool(self.google.is_available or (local and local.is_available))

    def _local_provider(self) -> TranslationProvider | None:
        if self.local is None and self._lazy_local:
            # Delayed import avoids a provider/module cycle and does not load a
            # model; FastLocalProvider only checks verified package metadata.
            from lingo.core.local_translation import FastLocalProvider
            self.local = FastLocalProvider()
            self._lazy_local = False
        return self.local

    def capabilities(self) -> dict[str, object]:
        local = self._local_provider()
        return {"batch": True, "local": bool(local and local.is_available), "premium": False, "max_remote_content_requests": 2}

    def health(self) -> dict[str, object]:
        return dict(self._last_health) or {"available": self.is_available, "router": self.VERSION}

    def warm_up(self, timeout_seconds: float = 1.5) -> bool:
        local = self._local_provider()
        local_ok = bool(local and local.warm_up(timeout_seconds=min(timeout_seconds, 0.5)))
        online_ok = self.google.warm_up(timeout_seconds=timeout_seconds)
        return local_ok or online_ok

    def cancel(self) -> None:
        self._cancelled.set()
        for provider in (self.google, self._local_provider()):
            if provider:
                provider.cancel()

    def translate(self, text: str, source: str, target: str) -> str:
        result = self.translate_many([text], source, target)
        return result.translations[0] if result.translations else ""

    def translate_many(self, texts: list[str], source: str, target: str, *, timeout_seconds: float = 2.5, max_chars: int = 4000, max_requests: int = 2, use_cache: bool = True) -> BatchTranslationResult:
        if not texts:
            return BatchTranslationResult([])
        self._cancelled.clear()
        started = time.perf_counter()
        namespace = f"{self.VERSION}|{source}|{target}|glossary:{self.glossary_revision}"
        output = [""] * len(texts)
        pending: list[int] = []
        cache_hits = 0
        if use_cache:
            for index, text in enumerate(texts):
                cached = _cache.get(text, source, target, namespace)
                if cached is not None:
                    output[index] = cached
                    cache_hits += 1
                else:
                    pending.append(index)
        else:
            pending = list(range(len(texts)))
        attempts: list[dict[str, object]] = []
        errors: dict[int, str] = {}
        local = self._local_provider()
        if pending:
            subset = [texts[index] for index in pending]
            online_result: BatchTranslationResult | None = None
            local_result: BatchTranslationResult | None = None
            # A warm local engine may start after a short soft deadline.  We
            # still prefer a valid Google answer if it arrives inside the full
            # quality window, so hedging never spends another remote request.
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="lingo-translate") as executor:
                online_future = executor.submit(self.google.translate_many, subset, source, target, timeout_seconds=timeout_seconds, max_chars=max_chars, max_requests=min(2, max_requests), use_cache=use_cache)
                try:
                    online_result = online_future.result(timeout=min(timeout_seconds, self.soft_deadline_seconds))
                except FutureTimeout:
                    if local and local.is_available:
                        local_future = executor.submit(local.translate_many, subset, source, target, timeout_seconds=timeout_seconds, max_chars=max_chars, max_requests=0, use_cache=use_cache)
                    else:
                        local_future = None
                    try:
                        online_result = online_future.result(timeout=max(0.01, timeout_seconds - self.soft_deadline_seconds))
                    except Exception:
                        online_result = None
                    if local_future:
                        try:
                            local_result = local_future.result(timeout=0.05 if online_result else timeout_seconds)
                        except Exception:
                            local_result = None
                except Exception:
                    online_result = None
            if online_result:
                attempts.extend(online_result.attempts)
                for offset, index in enumerate(pending):
                    value = online_result.translations[offset] if offset < len(online_result.translations) else ""
                    if value and value.strip() and value.strip().casefold() != texts[index].strip().casefold():
                        output[index] = value
                    else:
                        errors[index] = (online_result.errors.get(offset) if online_result.errors else "") or "online_invalid_response"
            unresolved = [index for index in pending if not output[index]]
            if unresolved and local and local.is_available:
                if local_result is None:
                    try:
                        local_result = local.translate_many([texts[index] for index in unresolved], source, target, timeout_seconds=max(0.1, timeout_seconds - (time.perf_counter() - started)), max_chars=max_chars, max_requests=0, use_cache=use_cache)
                    except Exception:
                        local_result = None
                if local_result:
                    attempts.append({"backend": getattr(local, "name", "local"), "reason": "local_fallback", "elapsed_seconds": local_result.elapsed_seconds})
                    for offset, index in enumerate(unresolved):
                        original_offset = pending.index(index) if local_result is not None and len(local_result.translations) == len(pending) else offset
                        value = local_result.translations[original_offset] if original_offset < len(local_result.translations) else ""
                        if value and value.strip():
                            output[index] = value
                            errors.pop(index, None)
                        else:
                            errors[index] = (local_result.errors.get(original_offset) if local_result.errors else "") or "local_unavailable"
            for index in pending:
                if output[index]:
                    _cache.put(texts[index], source, target, output[index], namespace)
        backend = "free_hybrid_local" if local and any(item.get("reason") == "local_fallback" for item in attempts) else "free_hybrid_google"
        self._last_health = {"available": any(output), "router": self.VERSION, "backend": backend, "cache_hits": cache_hits, "attempts": attempts}
        return BatchTranslationResult(output, request_count=sum(1 for item in attempts if item.get("endpoint")), cache_hits=cache_hits, errors=errors, backend=backend, attempts=attempts, elapsed_seconds=time.perf_counter() - started)

    def translate_batch(self, items: list[dict[str, str]], source: str, target: str, context: dict | None = None) -> list[dict[str, str]]:
        result = self.translate_many([str(item.get("text", "")) for item in items], source, target)
        return [{"id": str(item.get("id", index)), "text": result.translations[index]} for index, item in enumerate(items)]


# Реестр доступных провайдеров
ALL_PROVIDERS: list[TranslationProvider] = [
    GoogleProvider(),
    DeepLProvider(),
    OpenAIProvider(),
]

# Провайдер по умолчанию
DEFAULT_PROVIDER = FreeHybridTranslationRouter()
