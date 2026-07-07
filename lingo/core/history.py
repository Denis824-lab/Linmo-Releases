"""История переводов — SQLite в %LOCALAPPDATA%\\Lingo\\history.db."""

from __future__ import annotations

import os
import sqlite3
import time

from lingo.core.logging import get_logger

logger = get_logger("core.history")

_DB_DIR = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Lingo")
_DB_PATH = os.path.join(_DB_DIR, "history.db")

_conn: sqlite3.Connection | None = None


def _get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(_DB_DIR, exist_ok=True)
        logger.info("Подключение к БД: %s", _DB_PATH)
        _conn = sqlite3.connect(_DB_PATH, check_same_thread=False)
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                source      TEXT    NOT NULL,
                target      TEXT    NOT NULL,
                input_text  TEXT    NOT NULL,
                output_text TEXT    NOT NULL,
                provider    TEXT    NOT NULL DEFAULT 'Google',
                ts          REAL    NOT NULL
            )
        """)
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS favorites (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                source      TEXT    NOT NULL,
                target      TEXT    NOT NULL,
                input_text  TEXT    NOT NULL,
                output_text TEXT    NOT NULL,
                note        TEXT    NOT NULL DEFAULT '',
                ts          REAL    NOT NULL
            )
        """)
        _conn.execute("""
            CREATE TABLE IF NOT EXISTS glossary (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                source_lang TEXT    NOT NULL,
                target_lang TEXT    NOT NULL,
                term        TEXT    NOT NULL,
                translation TEXT    NOT NULL,
                ts          REAL    NOT NULL
            )
        """)
        _conn.commit()
    return _conn


def add_translation(source: str, target: str, input_text: str,
                    output_text: str, provider: str = "Google") -> None:
    """Сохранить перевод в историю."""
    if not input_text.strip() or not output_text.strip():
        return
    logger.debug("Сохранение перевода: %s -> %s (%d символов)", source, target, len(input_text))
    conn = _get_conn()
    conn.execute(
        "INSERT INTO history (source, target, input_text, output_text, provider, ts) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (source, target, input_text, output_text, provider, time.time()),
    )
    conn.commit()


def get_history(limit: int = 100) -> list[dict]:
    """Последние N записей истории (новые сверху)."""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT id, source, target, input_text, output_text, provider, ts "
        "FROM history ORDER BY ts DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        {"id": r[0], "source": r[1], "target": r[2], "input": r[3],
         "output": r[4], "provider": r[5], "ts": r[6]}
        for r in rows
    ]


def search_history(query: str, limit: int = 50) -> list[dict]:
    """Поиск по истории (input или output)."""
    conn = _get_conn()
    pattern = f"%{query}%"
    rows = conn.execute(
        "SELECT id, source, target, input_text, output_text, provider, ts "
        "FROM history "
        "WHERE input_text LIKE ? OR output_text LIKE ? "
        "ORDER BY ts DESC LIMIT ?",
        (pattern, pattern, limit),
    ).fetchall()
    return [
        {"id": r[0], "source": r[1], "target": r[2], "input": r[3],
         "output": r[4], "provider": r[5], "ts": r[6]}
        for r in rows
    ]


def delete_history_entry(entry_id: int) -> None:
    """Удалить запись по ID."""
    conn = _get_conn()
    conn.execute("DELETE FROM history WHERE id = ?", (entry_id,))
    conn.commit()


def clear_history() -> None:
    """Очистить всю историю."""
    conn = _get_conn()
    conn.execute("DELETE FROM history")
    conn.commit()


# ---- Избранное ----

def add_favorite(source: str, target: str, input_text: str,
                 output_text: str, note: str = "") -> None:
    """Добавить в избранное."""
    conn = _get_conn()
    conn.execute(
        "INSERT INTO favorites (source, target, input_text, output_text, note, ts) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (source, target, input_text, output_text, note, time.time()),
    )
    conn.commit()


def get_favorites(limit: int = 200) -> list[dict]:
    """Получить избранное (новые сверху)."""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT id, source, target, input_text, output_text, note, ts "
        "FROM favorites ORDER BY ts DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        {"id": r[0], "source": r[1], "target": r[2], "input": r[3],
         "output": r[4], "note": r[5], "ts": r[6]}
        for r in rows
    ]


def remove_favorite(entry_id: int) -> None:
    """Удалить из избранного по ID."""
    conn = _get_conn()
    conn.execute("DELETE FROM favorites WHERE id = ?", (entry_id,))
    conn.commit()


# ---- Глоссарий ----

def add_glossary_term(source_lang: str, target_lang: str,
                      term: str, translation: str) -> None:
    """Добавить пару «термин → перевод» в глоссарий."""
    conn = _get_conn()
    conn.execute(
        "INSERT INTO glossary (source_lang, target_lang, term, translation, ts) "
        "VALUES (?, ?, ?, ?, ?)",
        (source_lang, target_lang, term, translation, time.time()),
    )
    conn.commit()


def get_glossary(source_lang: str, target_lang: str) -> list[dict]:
    """Получить глоссарий для пары языков."""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT id, term, translation, ts FROM glossary "
        "WHERE source_lang = ? AND target_lang = ? ORDER BY ts DESC",
        (source_lang, target_lang),
    ).fetchall()
    return [
        {"id": r[0], "term": r[1], "translation": r[2], "ts": r[3]}
        for r in rows
    ]


def get_all_glossary() -> list[dict]:
    """Получить весь глоссарий."""
    conn = _get_conn()
    rows = conn.execute(
        "SELECT id, source_lang, target_lang, term, translation, ts "
        "FROM glossary ORDER BY ts DESC"
    ).fetchall()
    return [
        {"id": r[0], "source_lang": r[1], "target_lang": r[2],
         "term": r[3], "translation": r[4], "ts": r[5]}
        for r in rows
    ]


def remove_glossary_term(entry_id: int) -> None:
    """Удалить термин из глоссария по ID."""
    conn = _get_conn()
    conn.execute("DELETE FROM glossary WHERE id = ?", (entry_id,))
    conn.commit()


def apply_glossary(text: str, source_lang: str, target_lang: str) -> str:
    """Заменить термины из глоссария в тексте (регистр-зависимо)."""
    terms = get_glossary(source_lang, target_lang)
    if not terms:
        return text
    for entry in terms:
        text = text.replace(entry["term"], entry["translation"])
    return text
