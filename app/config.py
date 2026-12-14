"""Runtime settings for StudyMate API, read from environment variables.

Every value has a working default so the service runs with no configuration.
Set the environment variables (or a .env file loaded by your shell) to change
them. See .env.example for the full list.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DEV_SECRET = "dev-secret-change-me"

ANSWER_PROVIDERS = ("extractive", "openai")


class ConfigError(RuntimeError):
    """Raised when an environment value cannot be used."""


def _env_str(name: str, default: str) -> str:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip()


def _env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from None
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}, got {value}")
    return value


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return Path(raw.strip()).expanduser()


@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of the service configuration."""

    app_name: str
    version: str
    database_path: Path
    upload_dir: Path
    jwt_secret: str
    access_token_ttl_seconds: int
    max_upload_bytes: int
    max_pdf_pages: int
    chunk_tokens: int
    chunk_overlap_tokens: int
    default_top_k: int
    max_top_k: int
    answer_provider: str
    llm_api_key: str
    llm_base_url: str
    llm_model: str
    llm_timeout_seconds: int

    @property
    def using_dev_secret(self) -> bool:
        return self.jwt_secret == DEFAULT_DEV_SECRET

    @classmethod
    def from_env(cls) -> "Settings":
        settings = cls(
            app_name="StudyMate API",
            version="1.0.0",
            database_path=_env_path("STUDYMATE_DB_PATH", BASE_DIR / "studymate.db"),
            upload_dir=_env_path("STUDYMATE_UPLOAD_DIR", BASE_DIR / "data" / "uploads"),
            jwt_secret=_env_str("STUDYMATE_JWT_SECRET", DEFAULT_DEV_SECRET),
            access_token_ttl_seconds=_env_int(
                "STUDYMATE_TOKEN_TTL_SECONDS", 3600, minimum=60
            ),
            max_upload_bytes=_env_int(
                "STUDYMATE_MAX_UPLOAD_MB", 15, minimum=1, maximum=100
            )
            * 1024
            * 1024,
            max_pdf_pages=_env_int("STUDYMATE_MAX_PDF_PAGES", 200, minimum=1),
            chunk_tokens=_env_int("STUDYMATE_CHUNK_TOKENS", 180, minimum=40),
            chunk_overlap_tokens=_env_int(
                "STUDYMATE_CHUNK_OVERLAP_TOKENS", 40, minimum=0
            ),
            default_top_k=_env_int("STUDYMATE_DEFAULT_TOP_K", 5, minimum=1),
            max_top_k=_env_int("STUDYMATE_MAX_TOP_K", 20, minimum=1),
            answer_provider=_env_str("STUDYMATE_ANSWER_PROVIDER", "extractive").lower(),
            llm_api_key=_env_str("STUDYMATE_LLM_API_KEY", ""),
            llm_base_url=_env_str(
                "STUDYMATE_LLM_BASE_URL", "https://api.openai.com/v1"
            ).rstrip("/"),
            llm_model=_env_str("STUDYMATE_LLM_MODEL", "gpt-4o-mini"),
            llm_timeout_seconds=_env_int(
                "STUDYMATE_LLM_TIMEOUT_SECONDS", 30, minimum=1
            ),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.chunk_overlap_tokens >= self.chunk_tokens:
            raise ConfigError(
                "STUDYMATE_CHUNK_OVERLAP_TOKENS must be smaller than "
                "STUDYMATE_CHUNK_TOKENS"
            )
        if self.default_top_k > self.max_top_k:
            raise ConfigError(
                "STUDYMATE_DEFAULT_TOP_K cannot be larger than STUDYMATE_MAX_TOP_K"
            )
        if self.answer_provider not in ANSWER_PROVIDERS:
            raise ConfigError(
                "STUDYMATE_ANSWER_PROVIDER must be one of "
                f"{', '.join(ANSWER_PROVIDERS)}, got {self.answer_provider!r}"
            )
        if self.answer_provider == "openai" and not self.llm_api_key:
            raise ConfigError(
                "STUDYMATE_ANSWER_PROVIDER=openai requires STUDYMATE_LLM_API_KEY. "
                "Leave the provider as 'extractive' to run without an API key."
            )
