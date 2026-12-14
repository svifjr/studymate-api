"""PDF validation and per-page text extraction."""

from __future__ import annotations

import io
import re

from pypdf import PdfReader
from pypdf.errors import PdfReadError

_WHITESPACE_RUN = re.compile(r"[ \t\u00a0]+")
_BLANK_LINES = re.compile(r"\n{3,}")


class PdfError(Exception):
    """A PDF that cannot be used, with a user-facing message and a code."""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def looks_like_pdf(data: bytes) -> bool:
    """Cheap structural check before handing bytes to the parser."""
    return b"%PDF-" in data[:1024]


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _WHITESPACE_RUN.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = _BLANK_LINES.sub("\n\n", text)
    return text.strip()


def extract_pages(data: bytes, *, max_pages: int) -> list[str]:
    """Return the normalized text of each page, in order.

    Raises PdfError when the file is not a usable PDF, is too long, or has no
    extractable text at all (the usual sign of a scanned document).
    """
    if not looks_like_pdf(data):
        raise PdfError(
            "not_a_pdf",
            "The uploaded file is not a PDF. Upload a .pdf file exported from your slides or notes.",
            status_code=400,
        )
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:  # noqa: BLE001 - pypdf raises several types here
                raise PdfError(
                    "encrypted_pdf",
                    "The PDF is password protected. Remove the password and upload it again.",
                ) from None
        page_count = len(reader.pages)
        if page_count == 0:
            raise PdfError("empty_pdf", "The PDF has no pages.")
        if page_count > max_pages:
            raise PdfError(
                "too_many_pages",
                f"The PDF has {page_count} pages, more than the {max_pages} page limit.",
                status_code=413,
            )
        pages: list[str] = []
        for page in reader.pages:
            try:
                pages.append(_normalize(page.extract_text() or ""))
            except Exception:  # noqa: BLE001 - a single broken page should not fail the upload
                pages.append("")
    except PdfError:
        raise
    except (PdfReadError, ValueError, OSError) as exc:
        raise PdfError("unreadable_pdf", f"The PDF could not be read: {exc}") from None

    if not any(pages):
        raise PdfError(
            "no_text_layer",
            "No text could be extracted from this PDF. It looks like a scan, so it needs OCR before uploading.",
        )
    return pages
