"""HTTP routes for authentication, documents and questions."""

from __future__ import annotations

import dataclasses
import logging
import sqlite3
import time
from pathlib import Path

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import study
from .answering import build_answerer, not_found
from .config import Settings
from .db import Database, utcnow_iso
from .errors import APIError
from .i18n import ui_config
from .ingest import new_storage_path, process_document, write_upload
from .localmodel import (
    DEFAULT_OLLAMA_BASE_URL,
    DEFAULT_OLLAMA_MODEL,
    clear_overrides,
    save_overrides,
    status as model_status,
)
from .pdf import looks_like_pdf
from .quiz import QuizSource, make_quiz, score
from .retrieval import Chunk, bm25_rank
from .schemas import (
    AskRequest,
    BatchAccepted,
    BatchRejected,
    BatchUploadOut,
    AskResponse,
    ChunkOut,
    DocumentOut,
    FocusSessionOut,
    FocusStartRequest,
    FocusStateOut,
    HealthOut,
    HomeOut,
    LoginRequest,
    ModelEnableRequest,
    ModelStatusOut,
    PlanOut,
    QuizAttemptOut,
    QuizAttemptRequest,
    QuizOut,
    QuizRequest,
    RegisterRequest,
    ResumeOut,
    SubjectCreate,
    SubjectOut,
    TokenOut,
    UserOut,
)
from .security import TokenError, create_access_token, decode_access_token, hash_password, verify_password

logger = logging.getLogger("studymate")
router = APIRouter()
bearer_scheme = HTTPBearer(auto_error=False, description="JWT from POST /auth/login")

DOCUMENT_COLUMNS = (
    "id, filename, byte_size, page_count, chunk_count, status, error, created_at, processed_at"
)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db(request: Request) -> Database:
    return request.app.state.db


def _user_from_token(token: str, settings: Settings, db: Database) -> sqlite3.Row:
    unauthorized = APIError(
        401,
        "unauthorized",
        "A valid bearer token is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        claims = decode_access_token(token, secret=settings.jwt_secret)
        user_id = int(claims["sub"])
    except (TokenError, TypeError, ValueError):
        raise unauthorized from None
    conn = db.connect()
    try:
        user = conn.execute(
            "SELECT id, email, created_at FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if user is None:
        raise unauthorized
    return user


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> sqlite3.Row:
    """Resolve the caller from the Authorization header, or fail with 401."""
    if credentials is None or not credentials.credentials:
        raise APIError(
            401,
            "unauthorized",
            "A valid bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _user_from_token(credentials.credentials, settings, db)


def _owned_subject(conn: sqlite3.Connection, subject_id: int, user_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, name FROM subjects WHERE id = ? AND user_id = ?", (subject_id, user_id)
    ).fetchone()
    if row is None:
        raise APIError(404, "subject_not_found", "No subject with that id belongs to you.")
    return row


def _fetch_document(conn: sqlite3.Connection, document_id: int, user_id: int) -> sqlite3.Row:
    row = conn.execute(
        f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE id = ? AND user_id = ?",
        (document_id, user_id),
    ).fetchone()
    if row is None:
        raise APIError(404, "document_not_found", "No document with that id belongs to you.")
    return row


WEB_DIR = Path(__file__).resolve().parent / "web"


@router.get("/", include_in_schema=False)
def index() -> FileResponse:
    """The one-page interface, so the app is usable without Swagger."""
    return FileResponse(WEB_DIR / "index.html", media_type="text/html")


@router.get("/ui/config", tags=["system"])
def ui_strings() -> dict:
    """Languages and interface strings for the web UI."""
    return ui_config()


@router.get("/health", response_model=HealthOut, tags=["system"])
def health(settings: Settings = Depends(get_settings), db: Database = Depends(get_db)) -> HealthOut:
    conn = db.connect()
    try:
        documents = conn.execute("SELECT COUNT(*) AS n FROM documents").fetchone()["n"]
        chunks = conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
    finally:
        conn.close()
    return HealthOut(
        service=settings.app_name,
        version=settings.version,
        answer_provider=settings.answer_provider,
        answer_model=(
            settings.llm_model if settings.answer_provider != "extractive" else None
        ),
        documents=documents,
        chunks=chunks,
    )


@router.post("/auth/register", response_model=UserOut, status_code=201, tags=["auth"])
def register(
    payload: RegisterRequest,
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> UserOut:
    conn = db.connect()
    try:
        existing = conn.execute(
            "SELECT id FROM users WHERE email = ?", (payload.email,)
        ).fetchone()
        if existing is not None:
            raise APIError(409, "email_taken", "An account with that email already exists.")
        created_at = utcnow_iso()
        cursor = conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
            (payload.email, hash_password(payload.password), created_at),
        )
        conn.commit()
        return UserOut(id=int(cursor.lastrowid), email=payload.email, created_at=created_at)
    finally:
        conn.close()


@router.post("/auth/login", response_model=TokenOut, tags=["auth"])
def login(
    payload: LoginRequest,
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> TokenOut:
    conn = db.connect()
    try:
        user = conn.execute(
            "SELECT id, password_hash FROM users WHERE email = ?", (payload.email,)
        ).fetchone()
    finally:
        conn.close()
    if user is None or not verify_password(payload.password, user["password_hash"]):
        raise APIError(401, "invalid_credentials", "That email and password do not match.")
    token = create_access_token(
        subject=str(user["id"]),
        secret=settings.jwt_secret,
        ttl_seconds=settings.access_token_ttl_seconds,
    )
    return TokenOut(access_token=token, expires_in=settings.access_token_ttl_seconds)


@router.get("/auth/me", response_model=UserOut, tags=["auth"])
def me(user: sqlite3.Row = Depends(current_user)) -> UserOut:
    return UserOut(id=user["id"], email=user["email"], created_at=user["created_at"])


async def _read_limited(file: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        block = await file.read(1024 * 1024)
        if not block:
            break
        total += len(block)
        if total > max_bytes:
            raise APIError(
                413,
                "file_too_large",
                f"The file is larger than the {max_bytes // (1024 * 1024)} MB limit.",
            )
        chunks.append(block)
    if total == 0:
        raise APIError(400, "empty_upload", "The uploaded file is empty.")
    return b"".join(chunks)


@router.post("/documents", response_model=DocumentOut, status_code=201, tags=["documents"])
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(..., description="A text-based PDF"),
    subject_id: int | None = Form(default=None, description="Put the document in this subject."),
    user: sqlite3.Row = Depends(current_user),
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> DocumentOut:
    filename = Path(file.filename or "upload.pdf").name
    if not filename.lower().endswith(".pdf"):
        raise APIError(400, "not_a_pdf", "Upload a PDF file (the filename must end in .pdf).")

    data = await _read_limited(file, settings.max_upload_bytes)
    if not looks_like_pdf(data):
        raise APIError(400, "not_a_pdf", "The uploaded file is not a PDF.")

    storage_path = new_storage_path(settings)
    write_upload(settings, storage_path, data)
    created_at = utcnow_iso()
    conn = db.connect()
    try:
        if subject_id is not None:
            _owned_subject(conn, subject_id, user["id"])
        cursor = conn.execute(
            "INSERT INTO documents"
            " (user_id, filename, byte_size, storage_path, status, created_at, subject_id)"
            " VALUES (?, ?, ?, ?, 'pending', ?, ?)",
            (user["id"], filename, len(data), str(storage_path), created_at, subject_id),
        )
        conn.commit()
        document_id = int(cursor.lastrowid)
        row = conn.execute(
            f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
    finally:
        conn.close()

    background.add_task(process_document, db, settings, document_id)
    return DocumentOut(**dict(row))


MAX_BATCH_FILES = 20


def _store_document(
    conn: sqlite3.Connection,
    settings: Settings,
    user_id: int,
    filename: str,
    data: bytes,
    subject_id: int | None,
) -> int:
    """Write the bytes and the row for one upload. Shared by single and batch."""
    storage_path = new_storage_path(settings)
    write_upload(settings, storage_path, data)
    cursor = conn.execute(
        "INSERT INTO documents"
        " (user_id, filename, byte_size, storage_path, status, created_at, subject_id)"
        " VALUES (?, ?, ?, ?, 'pending', ?, ?)",
        (user_id, filename, len(data), str(storage_path), utcnow_iso(), subject_id),
    )
    conn.commit()
    return int(cursor.lastrowid)


@router.post("/documents/batch", response_model=BatchUploadOut, status_code=201, tags=["documents"])
async def upload_documents_batch(
    background: BackgroundTasks,
    files: list[UploadFile] = File(..., description="Several PDFs at once"),
    subject_id: int | None = Form(default=None, description="File every accepted PDF into this subject."),
    user: sqlite3.Row = Depends(current_user),
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> BatchUploadOut:
    """Upload several PDFs. One bad file is reported and the rest still go through."""
    if not files:
        raise APIError(400, "empty_upload", "Pick at least one PDF.")
    if len(files) > MAX_BATCH_FILES:
        raise APIError(
            400,
            "too_many_files",
            f"Upload at most {MAX_BATCH_FILES} PDFs at a time.",
            details={"max_files": MAX_BATCH_FILES},
        )

    conn = db.connect()
    accepted: list[BatchAccepted] = []
    rejected: list[BatchRejected] = []
    document_ids: list[int] = []
    try:
        if subject_id is not None:
            _owned_subject(conn, subject_id, user["id"])
        for upload in files:
            filename = Path(upload.filename or "upload.pdf").name
            try:
                if not filename.lower().endswith(".pdf"):
                    raise APIError(400, "not_a_pdf", "Upload a PDF file (the filename must end in .pdf).")
                data = await _read_limited(upload, settings.max_upload_bytes)
                if not looks_like_pdf(data):
                    raise APIError(400, "not_a_pdf", "The uploaded file is not a PDF.")
            except APIError as exc:
                rejected.append(BatchRejected(filename=filename, code=exc.code, message=exc.message))
                continue
            document_id = _store_document(conn, settings, user["id"], filename, data, subject_id)
            document_ids.append(document_id)
            row = conn.execute(
                f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE id = ?", (document_id,)
            ).fetchone()
            accepted.append(BatchAccepted(filename=filename, document=DocumentOut(**dict(row))))
    finally:
        conn.close()

    for document_id in document_ids:
        background.add_task(process_document, db, settings, document_id)
    return BatchUploadOut(accepted=accepted, rejected=rejected)


@router.get("/documents", response_model=list[DocumentOut], tags=["documents"])
def list_documents(
    user: sqlite3.Row = Depends(current_user), db: Database = Depends(get_db)
) -> list[DocumentOut]:
    conn = db.connect()
    try:
        rows = conn.execute(
            f"SELECT {DOCUMENT_COLUMNS} FROM documents WHERE user_id = ? ORDER BY id DESC",
            (user["id"],),
        ).fetchall()
    finally:
        conn.close()
    return [DocumentOut(**dict(row)) for row in rows]


@router.get("/documents/{document_id}", response_model=DocumentOut, tags=["documents"])
def get_document(
    document_id: int,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> DocumentOut:
    conn = db.connect()
    try:
        row = _fetch_document(conn, document_id, user["id"])
    finally:
        conn.close()
    return DocumentOut(**dict(row))


@router.get("/documents/{document_id}/chunks", response_model=list[ChunkOut], tags=["documents"])
def get_document_chunks(
    document_id: int,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> list[ChunkOut]:
    conn = db.connect()
    try:
        _fetch_document(conn, document_id, user["id"])
        rows = conn.execute(
            "SELECT id, page, ordinal, token_count, text FROM chunks"
            " WHERE document_id = ? ORDER BY ordinal",
            (document_id,),
        ).fetchall()
    finally:
        conn.close()
    return [ChunkOut(**dict(row)) for row in rows]


@router.delete("/documents/{document_id}", status_code=204, tags=["documents"])
def delete_document(
    document_id: int,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> Response:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT id, storage_path FROM documents WHERE id = ? AND user_id = ?",
            (document_id, user["id"]),
        ).fetchone()
        if row is None:
            raise APIError(404, "document_not_found", "No document with that id belongs to you.")
        conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
        conn.commit()
        storage_path = row["storage_path"]
    finally:
        conn.close()
    try:
        Path(storage_path).unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not delete stored file %s", storage_path)
    return Response(status_code=204)


@router.post("/ask", response_model=AskResponse, tags=["questions"])
def ask(
    payload: AskRequest,
    request: Request,
    user: sqlite3.Row = Depends(current_user),
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
) -> AskResponse:
    started = time.perf_counter()
    top_k = min(payload.top_k or settings.default_top_k, settings.max_top_k)

    conn = db.connect()
    try:
        params: list[object] = [user["id"]]
        query = (
            "SELECT c.id, c.document_id, c.page, c.ordinal, c.text, c.token_count,"
            " d.filename AS document_name"
            " FROM chunks c JOIN documents d ON d.id = c.document_id"
            " WHERE d.user_id = ? AND d.status = 'ready'"
        )
        if payload.document_ids:
            owned = {
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM documents WHERE user_id = ? AND id IN ("
                    + ",".join("?" for _ in payload.document_ids)
                    + ")",
                    [user["id"], *payload.document_ids],
                )
            }
            missing = [doc_id for doc_id in payload.document_ids if doc_id not in owned]
            if missing:
                raise APIError(
                    404,
                    "document_not_found",
                    "Some of the requested documents do not belong to you.",
                    details={"missing_document_ids": missing},
                )
            query += " AND d.id IN (" + ",".join("?" for _ in payload.document_ids) + ")"
            params.extend(payload.document_ids)
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()

    if not rows:
        raise APIError(
            400,
            "no_ready_documents",
            "There are no ready documents to search. Upload a PDF and wait for its status to become 'ready'.",
        )

    chunks = [
        Chunk(
            id=row["id"],
            document_id=row["document_id"],
            document_name=row["document_name"],
            page=row["page"],
            ordinal=row["ordinal"],
            text=row["text"],
            token_count=row["token_count"],
        )
        for row in rows
    ]

    answerer = request.app.state.answerer
    ranked = bm25_rank(payload.question, chunks, top_k=top_k)
    if not ranked:
        # Nothing in the notes shares a word with the question, so no provider
        # was consulted. Report the provider the server is configured with.
        result = not_found(settings.answer_provider)
    else:
        result = answerer.answer(payload.question, ranked, language=payload.answer_language)

    latency_ms = int((time.perf_counter() - started) * 1000)
    top_document = result.citations[0].document_id if result.citations else None
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO query_logs"
            " (user_id, question, top_k, grounded, latency_ms, created_at, document_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                user["id"],
                payload.question,
                top_k,
                1 if result.grounded else 0,
                latency_ms,
                utcnow_iso(),
                top_document,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # How the requested language was actually handled. A quoted answer is the
    # student's own sentence, so it is the document's language, and the page says
    # so out loud instead of passing the original off as a translation.
    translation = "not_requested"
    warning = result.warning
    warning_code = None
    if payload.answer_language is not None:
        if result.grounded and result.provider != "extractive":
            translation = "model"
        else:
            translation = "unavailable"
            warning_code = "translation_needs_model"
            note = (
                "Translation needs a running local model. The answer below is the "
                "document's own sentence, with its page, and nothing was translated."
            )
            warning = f"{warning} {note}".strip() if warning else note

    return AskResponse(
        question=payload.question,
        answer=result.answer,
        grounded=result.grounded,
        provider=result.provider,
        citations=[dataclasses.asdict(citation) for citation in result.citations],
        latency_ms=latency_ms,
        warning=warning,
        warning_code=warning_code,
        answer_language=payload.answer_language,
        translation=translation,
    )


# --- study state: subjects, the daily plan and focus sessions -----------------

OFFSET_QUERY = Query(
    0,
    ge=-840,
    le=840,
    description="Minutes the browser's local time is ahead of UTC, so 'today' is the student's day.",
)


@router.get("/subjects", response_model=list[SubjectOut], tags=["study"])
def list_subjects(
    user: sqlite3.Row = Depends(current_user), db: Database = Depends(get_db)
) -> list[SubjectOut]:
    conn = db.connect()
    try:
        return [SubjectOut(**vars(card)) for card in study.subject_cards(conn, user["id"])]
    finally:
        conn.close()


@router.post("/subjects", response_model=SubjectOut, status_code=201, tags=["study"])
def create_subject(
    payload: SubjectCreate,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> SubjectOut:
    conn = db.connect()
    try:
        try:
            cursor = conn.execute(
                "INSERT INTO subjects (user_id, name, created_at) VALUES (?, ?, ?)",
                (user["id"], payload.name, utcnow_iso()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            raise APIError(
                409, "subject_exists", "You already have a subject with that name."
            ) from None
        card = next(
            (item for item in study.subject_cards(conn, user["id"]) if item.id == cursor.lastrowid),
            None,
        )
    finally:
        conn.close()
    if card is None:
        raise APIError(500, "subject_missing", "The subject was created but could not be read back.")
    return SubjectOut(**vars(card))


@router.delete("/subjects/{subject_id}", status_code=204, tags=["study"])
def delete_subject(
    subject_id: int,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> Response:
    conn = db.connect()
    try:
        _owned_subject(conn, subject_id, user["id"])
        conn.execute("DELETE FROM subjects WHERE id = ? AND user_id = ?", (subject_id, user["id"]))
        conn.commit()
    finally:
        conn.close()
    return Response(status_code=204)


@router.get("/study/home", response_model=HomeOut, tags=["study"])
def home(
    utc_offset_minutes: int = OFFSET_QUERY,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> HomeOut:
    """Everything the home screen shows, counted from rows that really exist."""
    start, end = study.day_window(utc_offset_minutes)
    conn = db.connect()
    try:
        counts = conn.execute(
            "SELECT COUNT(*) AS total,"
            " SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END) AS ready"
            " FROM documents WHERE user_id = ?",
            (user["id"],),
        ).fetchone()
        return HomeOut(
            plan=PlanOut(**study.plan(conn, user["id"], start, end)),
            subjects=[SubjectOut(**vars(card)) for card in study.subject_cards(conn, user["id"])],
            resume=ResumeOut(**study.resume_point(conn, user["id"])),
            documents_total=int(counts["total"] or 0),
            documents_ready=int(counts["ready"] or 0),
        )
    finally:
        conn.close()


@router.get("/focus/today", response_model=FocusStateOut, tags=["focus"])
def focus_today(
    utc_offset_minutes: int = OFFSET_QUERY,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> FocusStateOut:
    start, end = study.day_window(utc_offset_minutes)
    conn = db.connect()
    try:
        return FocusStateOut(**study.focus_state(conn, user["id"], start, end))
    finally:
        conn.close()


@router.post("/focus/sessions", response_model=FocusStateOut, status_code=201, tags=["focus"])
def start_focus_session(
    payload: FocusStartRequest,
    utc_offset_minutes: int = OFFSET_QUERY,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> FocusStateOut:
    start, end = study.day_window(utc_offset_minutes)
    conn = db.connect()
    try:
        running = conn.execute(
            "SELECT id FROM focus_sessions WHERE user_id = ? AND ended_at IS NULL"
            " ORDER BY id DESC LIMIT 1",
            (user["id"],),
        ).fetchone()
        if running is not None:
            raise APIError(
                409,
                "focus_session_active",
                "A focus session is already running. Finish it before starting another.",
                details={"active_session_id": running["id"]},
            )
        if payload.subject_id is not None:
            _owned_subject(conn, payload.subject_id, user["id"])
        study.new_session(
            conn, user["id"], payload.minutes, payload.subject_id, (payload.label or "").strip() or None
        )
        return FocusStateOut(**study.focus_state(conn, user["id"], start, end))
    finally:
        conn.close()


def _session_for_user(conn: sqlite3.Connection, session_id: int, user_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM focus_sessions WHERE id = ? AND user_id = ?", (session_id, user_id)
    ).fetchone()
    if row is None:
        raise APIError(404, "focus_session_not_found", "No focus session with that id belongs to you.")
    if row["ended_at"] is not None:
        raise APIError(409, "focus_session_ended", "That focus session has already ended.")
    return row


@router.post("/focus/sessions/{session_id}/pause", response_model=FocusStateOut, tags=["focus"])
def pause_focus_session(
    session_id: int,
    utc_offset_minutes: int = OFFSET_QUERY,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> FocusStateOut:
    start, end = study.day_window(utc_offset_minutes)
    conn = db.connect()
    try:
        row = _session_for_user(conn, session_id, user["id"])
        if row["paused_at"] is None:
            conn.execute(
                "UPDATE focus_sessions SET paused_at = ? WHERE id = ?", (utcnow_iso(), session_id)
            )
            conn.commit()
        return FocusStateOut(**study.focus_state(conn, user["id"], start, end))
    finally:
        conn.close()


@router.post("/focus/sessions/{session_id}/resume", response_model=FocusStateOut, tags=["focus"])
def resume_focus_session(
    session_id: int,
    utc_offset_minutes: int = OFFSET_QUERY,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> FocusStateOut:
    start, end = study.day_window(utc_offset_minutes)
    conn = db.connect()
    try:
        row = _session_for_user(conn, session_id, user["id"])
        paused_at = study.parse_iso(row["paused_at"])
        if paused_at is not None:
            from datetime import datetime, timezone

            paused_for = int((datetime.now(timezone.utc) - paused_at).total_seconds())
            conn.execute(
                "UPDATE focus_sessions SET paused_at = NULL, paused_seconds = paused_seconds + ?"
                " WHERE id = ?",
                (max(0, paused_for), session_id),
            )
            conn.commit()
        return FocusStateOut(**study.focus_state(conn, user["id"], start, end))
    finally:
        conn.close()


@router.post("/focus/sessions/{session_id}/complete", response_model=FocusStateOut, tags=["focus"])
def complete_focus_session(
    session_id: int,
    utc_offset_minutes: int = OFFSET_QUERY,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> FocusStateOut:
    """Settle the session with the time it really ran, not the time it was planned for."""
    start, end = study.day_window(utc_offset_minutes)
    conn = db.connect()
    try:
        row = _session_for_user(conn, session_id, user["id"])
        elapsed = study.elapsed_seconds(row)
        completed = 1 if elapsed >= int(row["planned_seconds"]) - 5 else 0
        conn.execute(
            "UPDATE focus_sessions SET ended_at = ?, completed = ? WHERE id = ?",
            (utcnow_iso(), completed, session_id),
        )
        conn.commit()
        return FocusStateOut(**study.focus_state(conn, user["id"], start, end))
    finally:
        conn.close()


# --- quizzes built from the student's own PDFs --------------------------------


def _quiz_sources(conn: sqlite3.Connection, document_id: int, user_id: int) -> list[QuizSource]:
    document = _fetch_document(conn, document_id, user_id)
    if document["status"] != "ready":
        raise APIError(
            409,
            "document_not_ready",
            "That document is still being read. Try again when its status is ready.",
        )
    rows = conn.execute(
        "SELECT id, page, ordinal, text FROM chunks WHERE document_id = ? ORDER BY ordinal",
        (document_id,),
    ).fetchall()
    if not rows:
        raise APIError(400, "document_has_no_text", "That document has no text to ask questions about.")
    return [
        QuizSource(
            document_id=document_id,
            document_name=document["filename"],
            page=row["page"],
            chunk_id=row["id"],
            ordinal=row["ordinal"],
            text=row["text"],
        )
        for row in rows
    ]


@router.post("/quiz", response_model=QuizOut, tags=["quiz"])
def create_quiz(
    payload: QuizRequest,
    request: Request,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> QuizOut:
    """Build a quiz from the document. The seed is returned so the attempt can be scored."""
    import secrets

    conn = db.connect()
    try:
        sources = _quiz_sources(conn, payload.document_id, user["id"])
    finally:
        conn.close()
    seed = secrets.token_hex(6)
    built = make_quiz(
        request.app.state.answerer,
        sources,
        count=payload.question_count,
        seed=seed,
        language=payload.language,
    )
    if not built.questions:
        raise APIError(
            400,
            "quiz_not_possible",
            "This document does not have long enough sentences to build a question from.",
        )
    return QuizOut(
        document_id=payload.document_id,
        document_name=built.document_name,
        seed=seed,
        questions=[dataclasses.asdict(question) for question in built.questions],
    )


@router.post("/quiz/attempts", response_model=QuizAttemptOut, status_code=201, tags=["quiz"])
def record_quiz_attempt(
    payload: QuizAttemptRequest,
    request: Request,
    user: sqlite3.Row = Depends(current_user),
    db: Database = Depends(get_db),
) -> QuizAttemptOut:
    """Rebuild the same quiz from the seed and score it here, not on the client."""
    conn = db.connect()
    try:
        sources = _quiz_sources(conn, payload.document_id, user["id"])
        built = make_quiz(
            request.app.state.answerer,
            sources,
            count=payload.question_count,
            seed=payload.seed,
        )
        correct = score(built, [(answer.question_id, answer.chosen_index) for answer in payload.answers])
        created_at = utcnow_iso()
        cursor = conn.execute(
            "INSERT INTO quiz_attempts"
            " (user_id, document_id, question_count, correct_count, seed, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                user["id"],
                payload.document_id,
                len(built.questions),
                correct,
                payload.seed,
                created_at,
            ),
        )
        conn.commit()
        return QuizAttemptOut(
            id=int(cursor.lastrowid),
            document_id=payload.document_id,
            question_count=len(built.questions),
            correct_count=correct,
            created_at=created_at,
        )
    finally:
        conn.close()


# --- the local model switch ---------------------------------------------------


@router.get("/model/status", response_model=ModelStatusOut, tags=["model"])
def read_model_status(
    settings: Settings = Depends(get_settings),
    user: sqlite3.Row = Depends(current_user),
) -> ModelStatusOut:
    return ModelStatusOut(**model_status(settings))


@router.post("/model/enable", response_model=ModelStatusOut, tags=["model"])
def enable_model(
    payload: ModelEnableRequest,
    request: Request,
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> ModelStatusOut:
    """Turn the local model on, after checking it is really there."""
    base_url = payload.base_url or (
        settings.llm_base_url
        if settings.answer_provider != "extractive"
        else DEFAULT_OLLAMA_BASE_URL
    )
    model = payload.model or (
        settings.llm_model if settings.answer_provider != "extractive" else DEFAULT_OLLAMA_MODEL
    )
    current = model_status(settings)
    checked = model_status(
        dataclasses.replace(
            settings, answer_provider="ollama", llm_base_url=base_url, llm_model=model
        )
    )
    if not checked["reachable"]:
        raise APIError(
            409,
            "ollama_not_running",
            f"Nothing is listening at {base_url}. {checked['detail']}",
            details={"status": checked},
        )
    if not checked["model_installed"]:
        raise APIError(
            409,
            "model_not_pulled",
            f"Ollama is running but the model '{model}' is not pulled yet. "
            f"Run: ollama pull {model}",
            details={"status": checked},
        )

    new_settings = dataclasses.replace(
        settings, answer_provider="ollama", llm_base_url=base_url, llm_model=model
    )
    request.app.state.settings = new_settings
    request.app.state.answerer = build_answerer(new_settings)
    conn = db.connect()
    try:
        save_overrides(
            conn,
            {"answer_provider": "ollama", "llm_model": model, "llm_base_url": base_url},
        )
    finally:
        conn.close()
    logger.info("Local model enabled: %s at %s (was %s)", model, base_url, current["provider"])
    return ModelStatusOut(**model_status(new_settings))


@router.post("/model/disable", response_model=ModelStatusOut, tags=["model"])
def disable_model(
    request: Request,
    settings: Settings = Depends(get_settings),
    db: Database = Depends(get_db),
    user: sqlite3.Row = Depends(current_user),
) -> ModelStatusOut:
    """Go back to the built-in reader, which needs no model and no network."""
    new_settings = dataclasses.replace(settings, answer_provider="extractive")
    request.app.state.settings = new_settings
    request.app.state.answerer = build_answerer(new_settings)
    conn = db.connect()
    try:
        clear_overrides(conn)
    finally:
        conn.close()
    return ModelStatusOut(**model_status(new_settings))
