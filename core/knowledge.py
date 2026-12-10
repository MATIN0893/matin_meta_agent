"""Persistent MATIN META KNOWLEDGE BASE (SQLite) for learned skills and practice."""

import logging
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone

logger = logging.getLogger("MATIN.META.KNOWLEDGE")


def _db_path() -> str:
    explicit = os.getenv("MATIN_KB_PATH")
    if explicit:
        return explicit
    data_dir = os.getenv("MATIN_DATA_DIR", os.path.join(os.getcwd(), "data"))
    return os.path.join(data_dir, "forge_knowledge.db")


def _open(path: str) -> sqlite3.Connection:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _connect() -> sqlite3.Connection:
    try:
        return _open(_db_path())
    except (OSError, sqlite3.Error) as e:
        fallback = os.path.join(tempfile.gettempdir(), "forge-data", "forge_knowledge.db")
        logger.warning("Не удалось открыть базу знаний по основному пути: %s. Fallback: %s", e, fallback)
        return _open(fallback)


@contextmanager
def _db():
    conn = _connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    with _db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS knowledge (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                explanation TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                source_title TEXT NOT NULL DEFAULT '',
                version TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'изучено',
                level INTEGER NOT NULL DEFAULT 2,
                projects TEXT NOT NULL DEFAULT '',
                next_steps TEXT NOT NULL DEFAULT '',
                practical_idea TEXT NOT NULL DEFAULT '',
                UNIQUE(source_url, title)
            );
            CREATE TABLE IF NOT EXISTS practice (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                knowledge_id INTEGER,
                task TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'запланировано',
                result TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row(row: sqlite3.Row) -> dict:
    return dict(row)


def add_knowledge(entry: dict) -> int:
    init_db()
    with _db() as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO knowledge
                (created_at, category, title, summary, explanation, source_url,
                 source_title, version, status, level, projects, next_steps, practical_idea)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.get("created_at") or _now(),
                entry.get("category", "общее")[:80],
                entry.get("title", "")[:200],
                entry.get("summary", "")[:1200],
                entry.get("explanation", "")[:2500],
                entry.get("source_url", "")[:500],
                entry.get("source_title", "")[:200],
                entry.get("version", "")[:80],
                entry.get("status", "изучено")[:60],
                int(entry.get("level", 2)),
                entry.get("projects", "")[:500],
                entry.get("next_steps", "")[:500],
                entry.get("practical_idea", "")[:500],
            ),
        )
        if cur.rowcount:
            return int(cur.lastrowid)
        found = conn.execute(
            "SELECT id FROM knowledge WHERE source_url = ? AND title = ?",
            (entry.get("source_url", ""), entry.get("title", "")),
        ).fetchone()
        return int(found["id"]) if found else 0


def add_practice(knowledge_id: int | None, task: str) -> int:
    init_db()
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO practice (created_at, knowledge_id, task) VALUES (?, ?, ?)",
            (_now(), knowledge_id, task[:1000]),
        )
        return int(cur.lastrowid)


def search_knowledge(query: str = "", limit: int = 10) -> list[dict]:
    init_db()
    like = f"%{(query or '').strip()}%"
    with _db() as conn:
        if query:
            rows = conn.execute(
                """
                SELECT * FROM knowledge
                WHERE title LIKE ? OR summary LIKE ? OR category LIKE ?
                ORDER BY id DESC LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM knowledge ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [_row(r) for r in rows]


def list_knowledge(since: str = "", limit: int = 50) -> list[dict]:
    init_db()
    with _db() as conn:
        if since:
            rows = conn.execute(
                "SELECT * FROM knowledge WHERE created_at >= ? ORDER BY id DESC LIMIT ?",
                (since, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM knowledge ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [_row(r) for r in rows]


def list_practice(limit: int = 20) -> list[dict]:
    init_db()
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM practice ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_row(r) for r in rows]


def has_practice(knowledge_id: int) -> bool:
    init_db()
    with _db() as conn:
        row = conn.execute(
            "SELECT 1 FROM practice WHERE knowledge_id = ? LIMIT 1", (knowledge_id,)
        ).fetchone()
    return row is not None


def stats() -> dict:
    init_db()
    with _db() as conn:
        total = conn.execute("SELECT COUNT(*) AS c FROM knowledge").fetchone()["c"]
        practices = conn.execute("SELECT COUNT(*) AS c FROM practice").fetchone()["c"]
        categories = conn.execute(
            "SELECT category, COUNT(*) AS c FROM knowledge GROUP BY category ORDER BY c DESC"
        ).fetchall()
    return {
        "knowledge": total,
        "practice": practices,
        "categories": {r["category"]: r["c"] for r in categories},
    }


def set_meta(key: str, value: str) -> None:
    init_db()
    with _db() as conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def get_meta(key: str, default: str = "") -> str:
    init_db()
    with _db() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default
