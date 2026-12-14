"""SQLite connection handling and schema migrations.

The service uses plain SQLite through the standard library. Migrations are
versioned SQL scripts applied in order and recorded in ``schema_migrations``,
so an existing database is upgraded in place instead of being recreated.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS: list[tuple[str, str]] = [
    (
        "0001_initial",
        """
        BEGIN;

        CREATE TABLE users (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            email         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT    NOT NULL,
            created_at    TEXT    NOT NULL
        );

        CREATE TABLE documents (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            filename     TEXT    NOT NULL,
            byte_size    INTEGER NOT NULL,
            storage_path TEXT    NOT NULL,
            page_count   INTEGER NOT NULL DEFAULT 0,
            chunk_count  INTEGER NOT NULL DEFAULT 0,
            status       TEXT    NOT NULL
                         CHECK (status IN ('pending', 'processing', 'ready', 'failed')),
            error        TEXT,
            created_at   TEXT    NOT NULL,
            processed_at TEXT
        );

        CREATE INDEX idx_documents_user_id ON documents(user_id);

        CREATE TABLE chunks (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            page        INTEGER NOT NULL,
            ordinal     INTEGER NOT NULL,
            text        TEXT    NOT NULL,
            token_count INTEGER NOT NULL
        );

        CREATE INDEX idx_chunks_document_id ON chunks(document_id);

        CREATE TABLE query_logs (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            question   TEXT    NOT NULL,
            top_k      INTEGER NOT NULL,
            grounded   INTEGER NOT NULL,
            latency_ms INTEGER NOT NULL,
            created_at TEXT    NOT NULL
        );

        COMMIT;
        """,
    ),
]


def utcnow_iso() -> str:
    """Current UTC time as an ISO-8601 string with a trailing Z."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Database:
    """Owns the database path and hands out configured connections."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    def migrate(self) -> list[str]:
        """Apply every migration that has not run yet. Returns their names."""
        conn = self.connect()
        applied_now: list[str] = []
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version TEXT PRIMARY KEY,"
                " applied_at TEXT NOT NULL)"
            )
            conn.commit()
            done = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}
            for version, script in MIGRATIONS:
                if version in done:
                    continue
                conn.executescript(script)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, utcnow_iso()),
                )
                conn.commit()
                applied_now.append(version)
        finally:
            conn.close()
        return applied_now
