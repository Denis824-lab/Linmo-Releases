"""Облачная синхронизация — Firebase Firestore.

Синхронизирует историю, избранное и глоссарий между устройствами.
"""

from __future__ import annotations

import json
import time
from typing import Optional

from lingo.core.logging import get_logger

logger = get_logger(__name__)


def _get_firestore():
    """Получить Firestore client."""
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore

        if not firebase_admin._apps:
            cfg = _get_config()
            if not cfg.get("service_account_path"):
                return None

            cred = credentials.Certificate(cfg["service_account_path"])
            firebase_admin.initialize_app(cred)
            return firestore.client()
        return firestore.client()
    except Exception as e:
        logger.warning("Firestore not available: %s", e)
        return None


def _get_config():
    """Получить конфигурацию Firebase."""
    try:
        from lingo.config import secrets_example as cfg
        return {
            "service_account_path": getattr(cfg, "FIREBASE_SERVICE_ACCOUNT_PATH", ""),
            "project_id": getattr(cfg, "FIREBASE_PROJECT_ID", ""),
        }
    except Exception:
        return {"service_account_path": "", "project_id": ""}


def _get_user_id():
    """Получить ID текущего пользователя."""
    try:
        from lingo.account.token_store import get_stored_email
        from lingo.account.auth import AuthClient
        auth = AuthClient()
        user = auth.current_user()
        if user:
            return user.get("uid", "")
        return ""
    except Exception:
        return ""


def _collection_path(collection: str) -> str:
    """Путь к коллекции в Firestore."""
    user_id = _get_user_id()
    if not user_id:
        return ""
    return f"users/{user_id}/{collection}"


def _is_available() -> bool:
    """Доступна ли облачная синхронизация."""
    cfg = _get_config()
    return bool(cfg.get("service_account_path"))


# ---- Синхронизация истории ----

def sync_history_up(local_items: list[dict]) -> int:
    """Загрузить локальную историю в облако. Возвращает количество записей."""
    if not _is_available():
        return 0

    db = _get_firestore()
    if not db:
        return 0

    path = _collection_path("history")
    if not path:
        return 0

    count = 0
    for item in local_items:
        try:
            doc_ref = db.collection(path).document(str(item.get("id", "")))
            doc_ref.set({
                "source": item.get("source", ""),
                "target": item.get("target", ""),
                "input_text": item.get("input", ""),
                "output_text": item.get("output", ""),
                "provider": item.get("provider", ""),
                "ts": item.get("ts", 0),
                "synced_at": time.time(),
            })
            count += 1
        except Exception as e:
            logger.warning("Failed to sync history item: %s", e)

    logger.info("Synced %d history items to cloud", count)
    return count


def sync_history_down() -> list[dict]:
    """Загрузить историю из облака. Возвращает список записей."""
    if not _is_available():
        return []

    db = _get_firestore()
    if not db:
        return []

    path = _collection_path("history")
    if not path:
        return []

    try:
        docs = db.collection(path).order_by("ts").limit(1000).stream()
        items = []
        for doc in docs:
            data = doc.to_dict()
            items.append({
                "id": doc.id,
                "source": data.get("source", ""),
                "target": data.get("target", ""),
                "input": data.get("input_text", ""),
                "output": data.get("output_text", ""),
                "provider": data.get("provider", ""),
                "ts": data.get("ts", 0),
            })
        logger.info("Downloaded %d history items from cloud", len(items))
        return items
    except Exception as e:
        logger.warning("Failed to download history: %s", e)
        return []


def clear_cloud_history() -> bool:
    """Очистить историю в облаке."""
    if not _is_available():
        return False

    db = _get_firestore()
    if not db:
        return False

    path = _collection_path("history")
    if not path:
        return False

    try:
        docs = db.collection(path).stream()
        for doc in docs:
            doc.reference.delete()
        logger.info("Cleared cloud history")
        return True
    except Exception as e:
        logger.warning("Failed to clear cloud history: %s", e)
        return False


# ---- Синхронизация избранного ----

def sync_favorites_up(local_items: list[dict]) -> int:
    """Загрузить локальное избранное в облако."""
    if not _is_available():
        return 0

    db = _get_firestore()
    if not db:
        return 0

    path = _collection_path("favorites")
    if not path:
        return 0

    count = 0
    for item in local_items:
        try:
            doc_ref = db.collection(path).document(str(item.get("id", "")))
            doc_ref.set({
                "source": item.get("source", ""),
                "target": item.get("target", ""),
                "input_text": item.get("input", ""),
                "output_text": item.get("output", ""),
                "note": item.get("note", ""),
                "ts": item.get("ts", 0),
                "synced_at": time.time(),
            })
            count += 1
        except Exception as e:
            logger.warning("Failed to sync favorite item: %s", e)

    logger.info("Synced %d favorites to cloud", count)
    return count


def sync_favorites_down() -> list[dict]:
    """Загрузить избранное из облака."""
    if not _is_available():
        return []

    db = _get_firestore()
    if not db:
        return []

    path = _collection_path("favorites")
    if not path:
        return []

    try:
        docs = db.collection(path).order_by("ts").limit(500).stream()
        items = []
        for doc in docs:
            data = doc.to_dict()
            items.append({
                "id": doc.id,
                "source": data.get("source", ""),
                "target": data.get("target", ""),
                "input": data.get("input_text", ""),
                "output": data.get("output_text", ""),
                "note": data.get("note", ""),
                "ts": data.get("ts", 0),
            })
        logger.info("Downloaded %d favorites from cloud", len(items))
        return items
    except Exception as e:
        logger.warning("Failed to download favorites: %s", e)
        return []


# ---- Синхронизация глоссария ----

def sync_glossary_up(local_items: list[dict]) -> int:
    """Загрузить локальный глоссарий в облако."""
    if not _is_available():
        return 0

    db = _get_firestore()
    if not db:
        return 0

    path = _collection_path("glossary")
    if not path:
        return 0

    count = 0
    for item in local_items:
        try:
            doc_ref = db.collection(path).document(str(item.get("id", "")))
            doc_ref.set({
                "source_lang": item.get("source_lang", ""),
                "target_lang": item.get("target_lang", ""),
                "term": item.get("term", ""),
                "translation": item.get("translation", ""),
                "ts": item.get("ts", 0),
                "synced_at": time.time(),
            })
            count += 1
        except Exception as e:
            logger.warning("Failed to sync glossary item: %s", e)

    logger.info("Synced %d glossary items to cloud", count)
    return count


def sync_glossary_down() -> list[dict]:
    """Загрузить глоссарий из облака."""
    if not _is_available():
        return []

    db = _get_firestore()
    if not db:
        return []

    path = _collection_path("glossary")
    if not path:
        return []

    try:
        docs = db.collection(path).order_by("ts").limit(1000).stream()
        items = []
        for doc in docs:
            data = doc.to_dict()
            items.append({
                "id": doc.id,
                "source_lang": data.get("source_lang", ""),
                "target_lang": data.get("target_lang", ""),
                "term": data.get("term", ""),
                "translation": data.get("translation", ""),
                "ts": data.get("ts", 0),
            })
        logger.info("Downloaded %d glossary items from cloud", len(items))
        return items
    except Exception as e:
        logger.warning("Failed to download glossary: %s", e)
        return []


# ---- Полная синхронизация ----

def sync_all_up() -> dict:
    """Загрузить все данные в облако. Возвращает статистику."""
    from lingo.core.history import get_history, get_favorites, get_all_glossary

    stats = {"history": 0, "favorites": 0, "glossary": 0}

    history = get_history(limit=10000)
    stats["history"] = sync_history_up(history)

    favorites = get_favorites(limit=1000)
    stats["favorites"] = sync_favorites_up(favorites)

    glossary = get_all_glossary()
    stats["glossary"] = sync_glossary_up(glossary)

    logger.info("Full sync up: %s", stats)
    return stats


def sync_all_down() -> dict:
    """Загрузить все данные из облака. Возвращает статистику."""
    from lingo.core.history import (
        add_translation, add_favorite, add_glossary_term
    )

    stats = {"history": 0, "favorites": 0, "glossary": 0}

    history = sync_history_down()
    for item in history:
        add_translation(
            item["source"], item["target"],
            item["input"], item["output"], item["provider"]
        )
    stats["history"] = len(history)

    favorites = sync_favorites_down()
    for item in favorites:
        add_favorite(
            item["source"], item["target"],
            item["input"], item["output"], item["note"]
        )
    stats["favorites"] = len(favorites)

    glossary = sync_glossary_down()
    for item in glossary:
        add_glossary_term(
            item["source_lang"], item["target_lang"],
            item["term"], item["translation"]
        )
    stats["glossary"] = len(glossary)

    logger.info("Full sync down: %s", stats)
    return stats
