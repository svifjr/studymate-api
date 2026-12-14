"""Shared fixtures: a temporary app, real PDFs, and a logged-in client."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import PROVIDER_DEFAULTS, Settings  # noqa: E402
from app.factory import create_app  # noqa: E402

PASSWORD = "lecture-notes-2026"

LECTURE_PAGES = [
    [
        "Lecture 1: Introduction to Relational Databases.",
        "A database is an organized collection of data stored so it can be queried.",
        "The course has three lectures and one lab every week.",
    ],
    [
        "Office hours are held every Tuesday from 14:00 to 16:00 in room B204.",
        "Bring your laptop and your printed lab sheet to office hours.",
    ],
    [
        "The final exam covers chapters 1 through 6 and is worth 60 percent of the total grade.",
        "The midterm exam is worth 25 percent of the total grade.",
    ],
]


def make_settings(tmp_path: Path, **overrides) -> Settings:
    provider = overrides.get("answer_provider", "extractive")
    provider_defaults = PROVIDER_DEFAULTS[provider]
    values = dict(
        app_name="StudyMate API",
        version="1.0.0",
        database_path=tmp_path / "test.db",
        upload_dir=tmp_path / "uploads",
        jwt_secret="test-secret-key",
        access_token_ttl_seconds=3600,
        max_upload_bytes=5 * 1024 * 1024,
        max_pdf_pages=50,
        chunk_tokens=120,
        chunk_overlap_tokens=30,
        default_top_k=4,
        max_top_k=10,
        answer_provider="extractive",
        llm_api_key="",
        llm_base_url=provider_defaults["base_url"],
        llm_model=provider_defaults["model"],
        llm_timeout_seconds=10,
    )
    values.update(overrides)
    return Settings(**values)


def build_pdf(pages: list[list[str]]) -> bytes:
    """Render pages of plain text into a real PDF."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    for lines in pages:
        y = 740
        for line in lines:
            pdf.setFont("Helvetica", 12)
            pdf.drawString(60, y, line)
            y -= 22
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture()
def client(settings: Settings):
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture()
def other_client(tmp_path: Path):
    """A second app with its own database, for cross-user checks."""
    other_settings = make_settings(tmp_path / "other")
    (tmp_path / "other").mkdir(parents=True, exist_ok=True)
    with TestClient(create_app(other_settings)) as test_client:
        yield test_client


def _register_and_login(client: TestClient, email: str) -> dict[str, str]:
    response = client.post("/auth/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 201, response.text
    login = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.fixture()
def auth(client: TestClient) -> dict[str, str]:
    return _register_and_login(client, "saif@example.com")


@pytest.fixture()
def register() -> object:
    return _register_and_login


@pytest.fixture()
def upload_pdf(client: TestClient):
    """Upload a PDF as ``headers`` and wait until ingestion finishes."""

    def _upload(
        headers: dict[str, str],
        pages=None,
        name: str = "lecture.pdf",
        data: bytes | None = None,
        subject_id: int | None = None,
    ):
        payload = data if data is not None else build_pdf(pages or LECTURE_PAGES)
        form = {"subject_id": str(subject_id)} if subject_id is not None else None
        response = client.post(
            "/documents",
            headers=headers,
            files={"file": (name, payload, "application/pdf")},
            data=form,
        )
        assert response.status_code == 201, response.text
        document = response.json()
        for _ in range(100):
            current = client.get(f"/documents/{document['id']}", headers=headers)
            assert current.status_code == 200, current.text
            document = current.json()
            if document["status"] in {"ready", "failed"}:
                break
        return document

    return _upload
