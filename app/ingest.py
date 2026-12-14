"""The ingestion pipeline: store the upload, extract text, chunk, index."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from pathlib import Path

from .chunking import chunk_pages
from .config import Settings
from .db import Database, utcnow_iso
from .pdf import PdfError, extract_pages

logger = logging.getLogger("studymate")


def new_storage_path(settings: Settings) -> Path:
    """A collision-free path for one uploaded PDF."""
    return settings.upload_dir / f"{uuid.uuid4().hex}.pdf"


def write_upload(settings: Settings, path: Path, data: bytes) -> None:
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600)


def process_document(db: Database, settings: Settings, document_id: int) -> None:
    """Extract, chunk and store one document. Never raises: failures are recorded.

    Runs after the upload response is sent, so the client polls
    ``GET /documents/{id}`` until the status is ``ready`` or ``failed``.
    """
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT id, storage_path FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
        if row is None:
            logger.warning("Document %s disappeared before processing", document_id)
            return

        conn.execute(
            "UPDATE documents SET status = 'processing', error = NULL WHERE id = ?",
            (document_id,),
        )
        conn.commit()

        try:
            data = Path(row["storage_path"]).read_bytes()
            pages = extract_pages(data, max_pages=settings.max_pdf_pages)
            chunks = chunk_pages(
                pages,
                chunk_tokens=settings.chunk_tokens,
                overlap_tokens=settings.chunk_overlap_tokens,
            )
            if not chunks:
                raise PdfError("no_text_layer", "No usable text was found in this PDF.")
        except PdfError as exc:
            _mark_failed(conn, document_id, exc.message)
            return
        except OSError as exc:
            logger.exception("Could not read the stored PDF for document %s", document_id)
            _mark_failed(conn, document_id, f"The uploaded file could not be read: {exc}")
            return

        try:
            conn.execute("DELETE FROM chunks WHERE document_id = ?", (document_id,))
            conn.executemany(
                "INSERT INTO chunks (document_id, page, ordinal, text, token_count)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (document_id, chunk.page, chunk.ordinal, chunk.text, chunk.token_count)
                    for chunk in chunks
                ],
            )
            conn.execute(
                "UPDATE documents SET status = 'ready', page_count = ?, chunk_count = ?,"
                " processed_at = ?, error = NULL WHERE id = ?",
                (len(pages), len(chunks), utcnow_iso(), document_id),
            )
            conn.commit()
        except sqlite3.Error as exc:
            logger.exception("Could not store chunks for document %s", document_id)
            _mark_failed(conn, document_id, f"The text could not be stored: {exc}")
    finally:
        conn.close()


def _mark_failed(conn: sqlite3.Connection, document_id: int, message: str) -> None:
    conn.execute(
        "UPDATE documents SET status = 'failed', error = ?, processed_at = ? WHERE id = ?",
        (message, utcnow_iso(), document_id),
    )
    conn.commit()
