"""Subjects, the daily plan and focus sessions: the study state behind the UI.

Everything on the home screen is counted from rows that were really written:
a subject is a row the student created, a document belongs to one, a question
is credited to the document its best citation came from, a quiz attempt is
stored when it is scored, and a focus session is stored when it starts and
settled when it ends. Nothing on the screen is a placeholder, so an empty
account shows an empty account.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .db import utcnow_iso

FOCUS_TARGET_PER_DAY = 4
PLAN_MAX_TASKS = 6
ASK_TARGET_PER_DOCUMENT = 2
SUBJECT_COLORS = ("indigo", "amber", "green")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def day_window(utc_offset_minutes: int) -> tuple[str, str]:
    """The UTC bounds of the student's local day.

    The offset comes from the browser, so "today" is the day the student is
    actually having, without the server needing a timezone database.
    """
    offset = timedelta(minutes=utc_offset_minutes)
    local_now = datetime.now(timezone.utc) + offset
    local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = local_midnight - offset
    end = start + timedelta(days=1)
    return (
        start.isoformat(timespec="seconds").replace("+00:00", "Z"),
        end.isoformat(timespec="seconds").replace("+00:00", "Z"),
    )


@dataclass
class SubjectCard:
    id: int
    name: str
    initial: str
    color: str
    document_count: int
    document_id: int | None
    lesson: str | None
    accuracy: int | None
    quiz_questions: int


def _initial(name: str) -> str:
    for character in name.strip():
        if character.strip():
            return character.upper() if character.isascii() else character
    return "?"


def subject_cards(conn: sqlite3.Connection, user_id: int) -> list[SubjectCard]:
    rows = conn.execute(
        """
        SELECT s.id, s.name,
               (SELECT COUNT(*) FROM documents d
                 WHERE d.subject_id = s.id AND d.status = 'ready') AS document_count,
               (SELECT d.filename FROM documents d
                 WHERE d.subject_id = s.id AND d.status = 'ready'
                 ORDER BY d.id DESC LIMIT 1) AS lesson,
               (SELECT d.id FROM documents d
                 WHERE d.subject_id = s.id AND d.status = 'ready'
                 ORDER BY d.id DESC LIMIT 1) AS document_id,
               (SELECT COUNT(*) FROM quiz_attempts q
                 WHERE q.document_id IN (SELECT id FROM documents WHERE subject_id = s.id))
                    AS quiz_attempts,
               (SELECT COALESCE(SUM(q.question_count), 0) FROM quiz_attempts q
                 WHERE q.document_id IN (SELECT id FROM documents WHERE subject_id = s.id))
                    AS questions,
               (SELECT COALESCE(SUM(q.correct_count), 0) FROM quiz_attempts q
                 WHERE q.document_id IN (SELECT id FROM documents WHERE subject_id = s.id))
                    AS correct
          FROM subjects s
         WHERE s.user_id = ?
         ORDER BY s.id
        """,
        (user_id,),
    ).fetchall()

    cards: list[SubjectCard] = []
    for index, row in enumerate(rows):
        questions = int(row["questions"] or 0)
        correct = int(row["correct"] or 0)
        cards.append(
            SubjectCard(
                id=row["id"],
                name=row["name"],
                initial=_initial(row["name"]),
                color=SUBJECT_COLORS[index % len(SUBJECT_COLORS)],
                document_count=int(row["document_count"] or 0),
                document_id=row["document_id"],
                lesson=_lesson_name(row["lesson"]),
                accuracy=round(correct * 100 / questions) if questions else None,
                quiz_questions=questions,
            )
        )
    return cards


def _lesson_name(filename: str | None) -> str | None:
    if not filename:
        return None
    name = filename
    if name.lower().endswith(".pdf"):
        name = name[:-4]
    return name.replace("_", " ").replace("-", " ").strip()


def completed_focus_sessions(conn: sqlite3.Connection, user_id: int, start: str, end: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM focus_sessions"
        " WHERE user_id = ? AND completed = 1 AND started_at >= ? AND started_at < ?",
        (user_id, start, end),
    ).fetchone()
    return int(row["n"] or 0)


def plan(conn: sqlite3.Connection, user_id: int, start: str, end: str) -> dict:
    """Today's tasks, worked out from what has actually happened today."""
    tasks: list[dict] = []
    sessions = completed_focus_sessions(conn, user_id, start, end)
    tasks.append(
        {
            "id": "focus",
            "kind": "focus",
            "subject_id": None,
            "document_id": None,
            "target": 1,
            "progress": min(1, sessions),
            "done": sessions >= 1,
        }
    )

    # Documents that already have activity today come first, so the plan carries
    # on with what the student started instead of only listing the newest upload.
    documents = conn.execute(
        """
        SELECT d.id, d.filename, d.status, d.subject_id, s.name AS subject_name
          FROM documents d LEFT JOIN subjects s ON s.id = d.subject_id
         WHERE d.user_id = ?
         ORDER BY
           (SELECT COUNT(*) FROM query_logs q
             WHERE q.document_id = d.id AND q.created_at >= ? AND q.created_at < ?) DESC,
           (SELECT COUNT(*) FROM quiz_attempts a
             WHERE a.document_id = d.id AND a.created_at >= ? AND a.created_at < ?) DESC,
           d.id DESC
        """,
        (user_id, start, end, start, end),
    ).fetchall()
    ready = [row for row in documents if row["status"] == "ready"]
    pending = [row for row in documents if row["status"] in ("pending", "processing")]

    if not documents:
        tasks.append(
            {
                "id": "upload",
                "kind": "upload",
                "subject_id": None,
                "document_id": None,
                "target": 1,
                "progress": 0,
                "done": False,
            }
        )
    elif not ready:
        tasks.append(
            {
                "id": "waiting",
                "kind": "waiting",
                "subject_id": pending[0]["subject_id"] if pending else None,
                "document_id": pending[0]["id"] if pending else None,
                "target": 1,
                "progress": 0,
                "done": False,
            }
        )

    for row in ready:
        if len(tasks) >= PLAN_MAX_TASKS:
            break
        asked = conn.execute(
            "SELECT COUNT(*) AS n FROM query_logs"
            " WHERE user_id = ? AND document_id = ? AND created_at >= ? AND created_at < ?",
            (user_id, row["id"], start, end),
        ).fetchone()["n"]
        asked = int(asked or 0)
        tasks.append(
            {
                "id": f"ask:{row['id']}",
                "kind": "ask",
                "subject_id": row["subject_id"],
                "document_id": row["id"],
                "document_name": _lesson_name(row["filename"]),
                "subject_name": row["subject_name"],
                "target": ASK_TARGET_PER_DOCUMENT,
                "progress": min(ASK_TARGET_PER_DOCUMENT, asked),
                "done": asked >= ASK_TARGET_PER_DOCUMENT,
            }
        )
        if len(tasks) >= PLAN_MAX_TASKS:
            break
        quizzed = conn.execute(
            "SELECT COUNT(*) AS n FROM quiz_attempts"
            " WHERE user_id = ? AND document_id = ? AND created_at >= ? AND created_at < ?",
            (user_id, row["id"], start, end),
        ).fetchone()["n"]
        quizzed = int(quizzed or 0)
        tasks.append(
            {
                "id": f"quiz:{row['id']}",
                "kind": "quiz",
                "subject_id": row["subject_id"],
                "document_id": row["id"],
                "document_name": _lesson_name(row["filename"]),
                "subject_name": row["subject_name"],
                "target": 1,
                "progress": 1 if quizzed else 0,
                "done": quizzed >= 1,
            }
        )

    done = sum(1 for task in tasks if task["done"])
    return {"done": done, "total": len(tasks), "tasks": tasks}


def resume_point(conn: sqlite3.Connection, user_id: int) -> dict:
    """Where "carry on" should go: the last thing actually in progress."""
    active = conn.execute(
        "SELECT id FROM focus_sessions WHERE user_id = ? AND ended_at IS NULL"
        " ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if active is not None:
        return {"screen": "focus", "document_id": None}

    quiz = conn.execute(
        "SELECT document_id FROM quiz_attempts WHERE user_id = ? AND document_id IS NOT NULL"
        " ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if quiz is not None:
        return {"screen": "quiz", "document_id": quiz["document_id"]}

    asked = conn.execute(
        "SELECT document_id FROM query_logs WHERE user_id = ? AND document_id IS NOT NULL"
        " ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if asked is not None:
        return {"screen": "tutor", "document_id": asked["document_id"]}

    ready = conn.execute(
        "SELECT id FROM documents WHERE user_id = ? AND status = 'ready'"
        " ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if ready is not None:
        return {"screen": "tutor", "document_id": ready["id"]}
    return {"screen": "home", "document_id": None}


def elapsed_seconds(row: sqlite3.Row, now: datetime | None = None) -> int:
    """Seconds the session has really been running, pauses taken out."""
    now = now or datetime.now(timezone.utc)
    started = parse_iso(row["started_at"])
    if started is None:
        return 0
    elapsed = (now - started).total_seconds() - int(row["paused_seconds"] or 0)
    paused_at = parse_iso(row["paused_at"])
    if paused_at is not None:
        elapsed -= (now - paused_at).total_seconds()
    return max(0, int(elapsed))


def focus_state(conn: sqlite3.Connection, user_id: int, start: str, end: str) -> dict:
    active_row = conn.execute(
        "SELECT * FROM focus_sessions WHERE user_id = ? AND ended_at IS NULL"
        " ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()

    active = None
    if active_row is not None:
        elapsed = elapsed_seconds(active_row)
        planned = int(active_row["planned_seconds"])
        active = {
            "id": active_row["id"],
            "label": active_row["label"],
            "subject_id": active_row["subject_id"],
            "planned_seconds": planned,
            "elapsed_seconds": elapsed,
            "remaining_seconds": max(0, planned - elapsed),
            "paused": active_row["paused_at"] is not None,
            "started_at": active_row["started_at"],
        }

    completed = completed_focus_sessions(conn, user_id, start, end)
    finished = conn.execute(
        "SELECT id, label, planned_seconds, started_at, ended_at, completed,"
        " paused_seconds FROM focus_sessions"
        " WHERE user_id = ? AND ended_at IS NOT NULL AND started_at >= ? AND started_at < ?"
        " ORDER BY id DESC",
        (user_id, start, end),
    ).fetchall()
    return {
        "target": FOCUS_TARGET_PER_DAY,
        "completed_today": completed,
        "active": active,
        "sessions": [
            {
                "id": row["id"],
                "label": row["label"],
                "planned_seconds": row["planned_seconds"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "completed": bool(row["completed"]),
            }
            for row in finished
        ],
    }


def new_session(
    conn: sqlite3.Connection,
    user_id: int,
    minutes: int,
    subject_id: int | None,
    label: str | None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO focus_sessions"
        " (user_id, subject_id, label, planned_seconds, started_at, paused_seconds, completed)"
        " VALUES (?, ?, ?, ?, ?, 0, 0)",
        (user_id, subject_id, label, minutes * 60, utcnow_iso()),
    )
    conn.commit()
    return int(cursor.lastrowid)
