"""HTTP routes for authentication, documents and questions."""

from __future__ import annotations

import dataclasses
import logging
import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .answering import not_found
from .config import Settings
from .db import Database, utcnow_iso
from .errors import APIError
from .i18n import ui_config
from .ingest import new_storage_path, process_document, write_upload
from .pdf import looks_like_pdf
from .retrieval import Chunk, bm25_rank
from .schemas import (
    AskRequest,
    AskResponse,
    ChunkOut,
    DocumentOut,
    HealthOut,
    LoginRequest,
    RegisterRequest,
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
        cursor = conn.execute(
            "INSERT INTO documents (user_id, filename, byte_size, storage_path, status, created_at)"
            " VALUES (?, ?, ?, ?, 'pending', ?)",
            (user["id"], filename, len(data), str(storage_path), created_at),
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
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO query_logs (user_id, question, top_k, grounded, latency_ms, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (user["id"], payload.question, top_k, 1 if result.grounded else 0, latency_ms, utcnow_iso()),
        )
        conn.commit()
    finally:
        conn.close()

    return AskResponse(
        question=payload.question,
        answer=result.answer,
        grounded=result.grounded,
        provider=result.provider,
        citations=[dataclasses.asdict(citation) for citation in result.citations],
        latency_ms=latency_ms,
        warning=result.warning,
    )
