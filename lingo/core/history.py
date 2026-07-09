"""Typed application history stored in SQLite at %LOCALAPPDATA%\\Lingo\\history.db."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Any

from lingo.core.logging import get_logger

logger = get_logger("core.history")

ENTRY_TRANSLATOR = "translator"
ENTRY_SUBTITLES = "subtitles"
ENTRY_SCREEN = "screen"
ENTRY_DOCUMENTS = "documents"
ENTRY_TYPES = {
    ENTRY_TRANSLATOR,
    ENTRY_SUBTITLES,
    ENTRY_SCREEN,
    ENTRY_DOCUMENTS,
}

_DB_DIR = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Lingo")
_DB_PATH = os.path.join(_DB_DIR, "history.db")

_conn: sqlite3.Connection | None = None


def _row_to_entry(row: sqlite3.Row) -> dict[str, Any]:
    meta_raw = row["meta_json"] or "{}"
    try:
        meta = json.loads(meta_raw)
    except Exception:
        meta = {}
    return {
        "id": row["id"],
        "entry_type": row["entry_type"],
        "source": row["source_lang"],
        "target": row["target_lang"],
        "input": row["input_text"],
        "output": row["output_text"],
        "provider": row["provider"],
        "file_path": row["file_path"] or "",
        "result_path": row["result_path"] or "",
        "meta": meta if isinstance(meta, dict) else {},
        "ts": row["ts"],
    }


def _ensure_schema(conn: sqlite3.Connection) -> None:
    history_exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'history'"
    ).fetchone()
    favorites_exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'favorites'"
    ).fetchone()
    if history_exists:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(history)").fetchall()}
        if "entry_type" not in columns:
            logger.info("Legacy history schema detected, recreating typed history tables")
            conn.execute("DROP TABLE IF EXISTS history")
            conn.execute("DROP TABLE IF EXISTS favorites")
            history_exists = None
            favorites_exists = None

    if not history_exists:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS history (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_type   TEXT    NOT NULL,
                source_lang  TEXT    NOT NULL,
                target_lang  TEXT    NOT NULL,
                input_text   TEXT    NOT NULL DEFAULT '',
                output_text  TEXT    NOT NULL DEFAULT '',
                provider     TEXT    NOT NULL DEFAULT '',
                file_path    TEXT    NOT NULL DEFAULT '',
                result_path  TEXT    NOT NULL DEFAULT '',
                meta_json    TEXT    NOT NULL DEFAULT '{}',
                ts           REAL    NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_history_type_ts ON history(entry_type, ts DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_history_ts ON history(ts DESC)")

    if not favorites_exists:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS favorites (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                original_entry_id INTEGER NOT NULL DEFAULT 0,
                entry_type        TEXT    NOT NULL,
                source_lang       TEXT    NOT NULL,
                target_lang       TEXT    NOT NULL,
                input_text        TEXT    NOT NULL DEFAULT '',
                output_text       TEXT    NOT NULL DEFAULT '',
                provider          TEXT    NOT NULL DEFAULT '',
                file_path         TEXT    NOT NULL DEFAULT '',
                result_path       TEXT    NOT NULL DEFAULT '',
                meta_json         TEXT    NOT NULL DEFAULT '{}',
                ts                REAL    NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_favorites_type_ts ON favorites(entry_type, ts DESC)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS glossary (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            source_lang TEXT    NOT NULL,
            target_lang TEXT    NOT NULL,
            term        TEXT    NOT NULL,
            translation TEXT    NOT NULL,
            ts          REAL    NOT NULL
        )
        """
    )
    conn.commit()


def _get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(_DB_DIR, exist_ok=True)
        logger.info("Opening history database: %s", _DB_PATH)
        _conn = sqlite3.connect(_DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _ensure_schema(_conn)
    return _conn


def add_history_entry(
    entry_type: str,
    source_lang: str,
    target_lang: str,
    input_text: str = "",
    output_text: str = "",
    provider: str = "",
    file_path: str = "",
    result_path: str = "",
    meta: dict[str, Any] | None = None,
    ts: float | None = None,
) -> int:
    if entry_type not in ENTRY_TYPES:
        raise ValueError(f"Unsupported history entry type: {entry_type}")
    if not any((input_text.strip(), output_text.strip(), file_path.strip(), result_path.strip())):
        return 0
    conn = _get_conn()
    payload = json.dumps(meta or {}, ensure_ascii=False)
    cursor = conn.execute(
        """
        INSERT INTO history (
            entry_type, source_lang, target_lang, input_text, output_text,
            provider, file_path, result_path, meta_json, ts
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entry_type,
            source_lang or "",
            target_lang or "",
            input_text or "",
            output_text or "",
            provider or "",
            file_path or "",
            result_path or "",
            payload,
            ts or time.time(),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def add_translation(source: str, target: str, input_text: str, output_text: str, provider: str = "Google") -> int:
    return add_history_entry(
        ENTRY_TRANSLATOR,
        source,
        target,
        input_text=input_text,
        output_text=output_text,
        provider=provider,
    )


def add_subtitle_entry(
    source: str,
    target: str,
    original_text: str,
    translated_text: str,
    provider: str = "",
    meta: dict[str, Any] | None = None,
) -> int:
    return add_history_entry(
        ENTRY_SUBTITLES,
        source,
        target,
        input_text=original_text,
        output_text=translated_text,
        provider=provider,
        meta=meta,
    )


def add_screen_entry(
    source: str,
    target: str,
    input_text: str = "",
    output_text: str = "",
    provider: str = "",
    file_path: str = "",
    result_path: str = "",
    meta: dict[str, Any] | None = None,
) -> int:
    return add_history_entry(
        ENTRY_SCREEN,
        source,
        target,
        input_text=input_text,
        output_text=output_text,
        provider=provider,
        file_path=file_path,
        result_path=result_path,
        meta=meta,
    )


def add_document_entry(
    source: str,
    target: str,
    file_path: str,
    result_path: str,
    provider: str = "",
    input_text: str = "",
    output_text: str = "",
    meta: dict[str, Any] | None = None,
) -> int:
    return add_history_entry(
        ENTRY_DOCUMENTS,
        source,
        target,
        input_text=input_text,
        output_text=output_text,
        provider=provider,
        file_path=file_path,
        result_path=result_path,
        meta=meta,
    )


def _build_filters(
    entry_type: str | None = None,
    query: str = "",
    provider: str = "",
    language_pair: str = "",
    since_ts: float | None = None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if entry_type and entry_type in ENTRY_TYPES:
        clauses.append("entry_type = ?")
        params.append(entry_type)
    if query.strip():
        pattern = f"%{query.strip()}%"
        clauses.append("(input_text LIKE ? OR output_text LIKE ? OR file_path LIKE ? OR result_path LIKE ? OR meta_json LIKE ?)")
        params.extend([pattern, pattern, pattern, pattern, pattern])
    if provider.strip():
        clauses.append("provider = ?")
        params.append(provider.strip())
    if language_pair.strip() and "->" in language_pair:
        src, tgt = [part.strip() for part in language_pair.split("->", 1)]
        clauses.append("source_lang = ? AND target_lang = ?")
        params.extend([src, tgt])
    if since_ts is not None:
        clauses.append("ts >= ?")
        params.append(float(since_ts))
    return clauses, params


def _fetch_entries(
    table: str,
    limit: int = 100,
    entry_type: str | None = None,
    query: str = "",
    provider: str = "",
    language_pair: str = "",
    since_ts: float | None = None,
) -> list[dict[str, Any]]:
    conn = _get_conn()
    clauses, params = _build_filters(entry_type, query, provider, language_pair, since_ts)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT id, entry_type, source_lang, target_lang, input_text, output_text,
               provider, file_path, result_path, meta_json, ts
        FROM {table}
        {where}
        ORDER BY ts DESC
        LIMIT ?
        """,
        (*params, limit),
    ).fetchall()
    return [_row_to_entry(row) for row in rows]


def get_history(
    limit: int = 100,
    entry_type: str | None = None,
    query: str = "",
    provider: str = "",
    language_pair: str = "",
    since_ts: float | None = None,
) -> list[dict[str, Any]]:
    return _fetch_entries("history", limit, entry_type, query, provider, language_pair, since_ts)


def search_history(query: str, limit: int = 50, entry_type: str | None = None) -> list[dict[str, Any]]:
    return get_history(limit=limit, entry_type=entry_type, query=query)


def get_history_entry(entry_id: int) -> dict[str, Any] | None:
    conn = _get_conn()
    row = conn.execute(
        """
        SELECT id, entry_type, source_lang, target_lang, input_text, output_text,
               provider, file_path, result_path, meta_json, ts
        FROM history WHERE id = ?
        """,
        (entry_id,),
    ).fetchone()
    return _row_to_entry(row) if row else None


def delete_history_entry(entry_id: int) -> None:
    conn = _get_conn()
    conn.execute("DELETE FROM history WHERE id = ?", (entry_id,))
    conn.execute("DELETE FROM favorites WHERE original_entry_id = ? OR id = ?", (entry_id, entry_id))
    conn.commit()


def clear_history(entry_type: str | None = None) -> None:
    conn = _get_conn()
    if entry_type and entry_type in ENTRY_TYPES:
        conn.execute("DELETE FROM history WHERE entry_type = ?", (entry_type,))
    else:
        conn.execute("DELETE FROM history")
    conn.commit()


def add_favorite(source: str, target: str, input_text: str, output_text: str, note: str = "") -> int:
    meta = {"note": note} if note else {}
    return add_favorite_entry(
        {
            "entry_type": ENTRY_TRANSLATOR,
            "source": source,
            "target": target,
            "input": input_text,
            "output": output_text,
            "provider": "",
            "file_path": "",
            "result_path": "",
            "meta": meta,
            "ts": time.time(),
        }
    )


def add_favorite_entry(entry: dict[str, Any], original_entry_id: int = 0) -> int:
    conn = _get_conn()
    payload = json.dumps(entry.get("meta") or {}, ensure_ascii=False)
    cursor = conn.execute(
        """
        INSERT INTO favorites (
            original_entry_id, entry_type, source_lang, target_lang, input_text, output_text,
            provider, file_path, result_path, meta_json, ts
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            original_entry_id,
            entry.get("entry_type") or ENTRY_TRANSLATOR,
            entry.get("source") or "",
            entry.get("target") or "",
            entry.get("input") or "",
            entry.get("output") or "",
            entry.get("provider") or "",
            entry.get("file_path") or "",
            entry.get("result_path") or "",
            payload,
            entry.get("ts") or time.time(),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def add_favorite_by_entry_id(entry_id: int) -> int:
    entry = get_history_entry(entry_id)
    if entry is None:
        return 0
    return add_favorite_entry(entry, original_entry_id=entry_id)


def get_favorites(
    limit: int = 200,
    entry_type: str | None = None,
    query: str = "",
    provider: str = "",
    language_pair: str = "",
    since_ts: float | None = None,
) -> list[dict[str, Any]]:
    return _fetch_entries("favorites", limit, entry_type, query, provider, language_pair, since_ts)


def remove_favorite(entry_id: int) -> None:
    conn = _get_conn()
    conn.execute("DELETE FROM favorites WHERE id = ?", (entry_id,))
    conn.commit()


def get_available_providers(table: str = "history", entry_type: str | None = None) -> list[str]:
    conn = _get_conn()
    if entry_type and entry_type in ENTRY_TYPES:
        rows = conn.execute(
            f"SELECT DISTINCT provider FROM {table} WHERE entry_type = ? AND provider != '' ORDER BY provider COLLATE NOCASE",
            (entry_type,),
        ).fetchall()
    else:
        rows = conn.execute(
            f"SELECT DISTINCT provider FROM {table} WHERE provider != '' ORDER BY provider COLLATE NOCASE"
        ).fetchall()
    return [row[0] for row in rows if row[0]]


def get_available_language_pairs(table: str = "history", entry_type: str | None = None) -> list[str]:
    conn = _get_conn()
    if entry_type and entry_type in ENTRY_TYPES:
        rows = conn.execute(
            f"""
            SELECT DISTINCT source_lang, target_lang
            FROM {table}
            WHERE entry_type = ? AND (source_lang != '' OR target_lang != '')
            ORDER BY source_lang, target_lang
            """,
            (entry_type,),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT DISTINCT source_lang, target_lang
            FROM {table}
            WHERE (source_lang != '' OR target_lang != '')
            ORDER BY source_lang, target_lang
            """
        ).fetchall()
    return [f"{row[0]} -> {row[1]}" for row in rows if row[0] or row[1]]


def add_glossary_term(source_lang: str, target_lang: str, term: str, translation: str) -> None:
    conn = _get_conn()
    conn.execute(
        """
        INSERT INTO glossary (source_lang, target_lang, term, translation, ts)
        VALUES (?, ?, ?, ?, ?)
        """,
        (source_lang, target_lang, term, translation, time.time()),
    )
    conn.commit()


def get_glossary(source_lang: str, target_lang: str) -> list[dict[str, Any]]:
    conn = _get_conn()
    rows = conn.execute(
        """
        SELECT id, term, translation, ts
        FROM glossary
        WHERE source_lang = ? AND target_lang = ?
        ORDER BY ts DESC
        """,
        (source_lang, target_lang),
    ).fetchall()
    return [{"id": row[0], "term": row[1], "translation": row[2], "ts": row[3]} for row in rows]


def get_all_glossary() -> list[dict[str, Any]]:
    conn = _get_conn()
    rows = conn.execute(
        """
        SELECT id, source_lang, target_lang, term, translation, ts
        FROM glossary
        ORDER BY ts DESC
        """
    ).fetchall()
    return [
        {
            "id": row[0],
            "source_lang": row[1],
            "target_lang": row[2],
            "term": row[3],
            "translation": row[4],
            "ts": row[5],
        }
        for row in rows
    ]


def remove_glossary_term(entry_id: int) -> None:
    conn = _get_conn()
    conn.execute("DELETE FROM glossary WHERE id = ?", (entry_id,))
    conn.commit()


def apply_glossary(text: str, source_lang: str, target_lang: str) -> str:
    terms = get_glossary(source_lang, target_lang)
    if not terms:
        return text
    for entry in terms:
        text = text.replace(entry["term"], entry["translation"])
    return text
