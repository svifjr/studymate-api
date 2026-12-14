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
    (
        "0002_study",
        """
        BEGIN;

        -- A subject is a folder the student creates (رياضيات, فيزياء, ...).
        -- Documents belong to a subject or to nothing, and the home screen
        -- counts only what is actually stored here.
        CREATE TABLE subjects (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name       TEXT    NOT NULL,
            created_at TEXT    NOT NULL
        );

        CREATE UNIQUE INDEX idx_subjects_user_name ON subjects(user_id, name);

        ALTER TABLE documents ADD COLUMN subject_id INTEGER
            REFERENCES subjects(id) ON DELETE SET NULL;

        CREATE INDEX idx_documents_subject_id ON documents(subject_id);

        -- A question is credited to the document its best citation came from,
        -- so "questions asked today about this document" is a real count.
        ALTER TABLE query_logs ADD COLUMN document_id INTEGER
            REFERENCES documents(id) ON DELETE SET NULL;

        -- Focus sessions are stored when they start and settled when they end,
        -- so the timer keeps the right time across a reload or a closed tab.
        CREATE TABLE focus_sessions (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            subject_id     INTEGER REFERENCES subjects(id) ON DELETE SET NULL,
            label          TEXT,
            planned_seconds INTEGER NOT NULL,
            started_at     TEXT    NOT NULL,
            paused_at      TEXT,
            paused_seconds INTEGER NOT NULL DEFAULT 0,
            ended_at       TEXT,
            completed      INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX idx_focus_sessions_user ON focus_sessions(user_id, started_at);

        CREATE TABLE quiz_attempts (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id        INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            document_id    INTEGER REFERENCES documents(id) ON DELETE CASCADE,
            question_count INTEGER NOT NULL,
            correct_count  INTEGER NOT NULL,
            seed           TEXT    NOT NULL,
            created_at     TEXT    NOT NULL
        );

        CREATE INDEX idx_quiz_attempts_user ON quiz_attempts(user_id, created_at);

        -- Provider choice made from the page, so it survives a restart.
        CREATE TABLE app_settings (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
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
