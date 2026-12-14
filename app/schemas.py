"""Request and response models with their validation rules."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
MAX_QUESTION_LENGTH = 500


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., max_length=254, examples=["saif@example.com"])
    password: str = Field(..., examples=["correct horse battery"])

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not EMAIL_PATTERN.match(cleaned):
            raise ValueError("must be a valid email address")
        return cleaned

    @field_validator("password")
    @classmethod
    def _valid_password(cls, value: str) -> str:
        if len(value) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"must be at least {MIN_PASSWORD_LENGTH} characters")
        if len(value) > MAX_PASSWORD_LENGTH:
            raise ValueError(f"must be at most {MAX_PASSWORD_LENGTH} characters")
        return value


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., max_length=254)
    password: str = Field(...)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class UserOut(BaseModel):
    id: int
    email: str
    created_at: str


class TokenOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class DocumentOut(BaseModel):
    id: int
    filename: str
    byte_size: int
    page_count: int
    chunk_count: int
    status: Literal["pending", "processing", "ready", "failed"]
    error: str | None = None
    created_at: str
    processed_at: str | None = None


class ChunkOut(BaseModel):
    id: int
    page: int
    ordinal: int
    token_count: int
    text: str


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., examples=["When are the office hours?"])
    top_k: int | None = Field(default=None, ge=1, le=50)
    document_ids: list[int] | None = Field(
        default=None,
        max_length=100,
        description="Restrict retrieval to these documents. Defaults to every ready document.",
    )
    answer_language: Literal["ar", "en", "es", "fr"] | None = Field(
        default=None,
        description=(
            "Language for a generated answer. The quoted provider always answers in the "
            "language of the document, so this only changes the wording when a model is used."
        ),
    )

    @field_validator("question")
    @classmethod
    def _valid_question(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if len(cleaned) < 3:
            raise ValueError("must be at least 3 characters")
        if len(cleaned) > MAX_QUESTION_LENGTH:
            raise ValueError(f"must be at most {MAX_QUESTION_LENGTH} characters")
        return cleaned

    @field_validator("document_ids")
    @classmethod
    def _unique_document_ids(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("must not be empty when provided")
        if any(item < 1 for item in value):
            raise ValueError("must contain positive document ids")
        return sorted(set(value))


class Citation(BaseModel):
    marker: int
    document_id: int
    document_name: str
    page: int
    chunk_id: int
    snippet: str
    score: float


class AskResponse(BaseModel):
    question: str
    answer: str
    grounded: bool
    provider: str
    citations: list[Citation]
    latency_ms: int
    warning: str | None = None


class HealthOut(BaseModel):
    status: Literal["ok"] = "ok"
    service: str
    version: str
    answer_provider: str
    answer_model: str | None = None
    documents: int
    chunks: int
