"""Абстракция поставщика перевода.

Реализации:
  - GoogleProvider   — бесплатный Google Translate (deep-translator) с кэшем и retry.
  - DeepLProvider    — DeepL API (Premium).
  - OpenAIProvider   — OpenAI GPT (Premium).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from abc import ABC, abstractmethod

def _get_config():
    try:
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

    def get(self, text: str, source: str, target: str) -> str | None:
        key = self._key(text, source, target)
        return self._data.get(key)

    def put(self, text: str, source: str, target: str, translated: str):
        key = self._key(text, source, target)
        self._data[key] = translated
        if len(self._data) > 10000:
            keys = list(self._data.keys())
            for k in keys[:2000]:
                del self._data[k]
        self._save()

    @staticmethod
    def _key(text: str, source: str, target: str) -> str:
        h = hashlib.md5(f"{source}:{target}:{text}".encode()).hexdigest()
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


class GoogleProvider(TranslationProvider):
    """Бесплатный Google Translate через прямой HTTP (без deep-translator)."""

    _CHUNK_LIMIT = 4500
    _MYMEMORY_CHUNK_LIMIT = 450
    _COOLDOWN_SECONDS = 60
    _google_cooldown_until: float = 0

    @property
    def name(self) -> str:
        return "Google"

    @property
    def is_available(self) -> bool:
        return True

    def translate(self, text: str, source: str, target: str) -> str:
        if not text or not text.strip():
            return ""

        from lingo.core.logging import get_logger
        logger = get_logger("core.translate_providers")

        cached = _cache.get(text, source, target)
        if cached is not None and not _looks_like_provider_error(cached):
            return cached

        chunks = self._split(text)
        out: list[str] = []

        for chunk in chunks:
            if not chunk.strip():
                out.append(chunk)
                continue
            translated = self._translate_direct(chunk, source, target, logger)
            out.append(translated)

        result = "\n".join(out)
        if result.strip() and not _looks_like_provider_error(result):
            _cache.put(text, source, target, result)
        return result

    def _translate_direct(self, text: str, source: str, target: str, logger) -> str:
        import requests
        import urllib.parse

        if time.time() < self._google_cooldown_until:
            return self._translate_mymemory(text, source, target, logger) or text

        sl = source if source != "auto" else "auto"
        tl = target

        url = "https://translate.googleapis.com/translate_a/single"
        params = {
            "client": "gtx",
            "sl": sl,
            "tl": tl,
            "dt": "t",
            "q": text,
        }

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }

        try:
            resp = requests.get(url, params=params, headers=headers, timeout=15)
            if resp.status_code == 429:
                logger.warning("Google HTTP 429, cooldown %ds", self._COOLDOWN_SECONDS)
                self._google_cooldown_until = time.time() + self._COOLDOWN_SECONDS
                return self._translate_mymemory(text, source, target, logger) or text

            data = resp.json()
            if data and data[0]:
                translated = "".join(part[0] for part in data[0] if part[0])
                if translated and not _looks_like_provider_error(translated):
                    return translated
        except Exception as e:
            logger.warning("Google direct error: %s", e)

        return self._translate_mymemory(text, source, target, logger) or text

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


# Реестр доступных провайдеров
ALL_PROVIDERS: list[TranslationProvider] = [
    GoogleProvider(),
    DeepLProvider(),
    OpenAIProvider(),
]

# Провайдер по умолчанию
DEFAULT_PROVIDER = GoogleProvider()
