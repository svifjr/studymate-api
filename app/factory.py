"""Build the FastAPI application from a Settings object."""

from __future__ import annotations

import dataclasses
import logging

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .answering import build_answerer
from .api import WEB_DIR, router
from .config import BASE_DIR, Settings
from .db import Database
from .errors import register_error_handlers
from .localmodel import load_overrides

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)


def load_dotenv_if_present() -> None:
    """Read .env from the project root when it exists, so the file in .env.example works."""
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        logging.getLogger("studymate").warning(
            "Found .env but python-dotenv is not installed. Install it with "
            "`pip install python-dotenv`, or export the variables yourself."
        )
        return
    load_dotenv(env_file)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the app, apply migrations and wire up dependencies."""
    if settings is None:
        load_dotenv_if_present()
    settings = settings or Settings.from_env()
    db = Database(settings.database_path)
    applied = db.migrate()

    # A provider chosen from the page wins over the environment, so the switch
    # survives a restart instead of quietly reverting to the built-in reader.
    conn = db.connect()
    try:
        overrides = load_overrides(conn)
    finally:
        conn.close()
    if overrides:
        settings = dataclasses.replace(settings, **overrides)

    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        summary="Ask questions about your own lecture PDFs, with page citations.",
        description=(
            "Upload lecture PDFs, then ask questions and get answers built from "
            "your own notes. Every answer carries the document and page it came from. "
            "Authenticate with `POST /auth/login` and send the token as "
            "`Authorization: Bearer <token>`."
        ),
    )
    app.state.settings = settings
    app.state.db = db
    app.state.answerer = build_answerer(settings)

    if applied:
        logging.getLogger("studymate").info("Applied migrations: %s", ", ".join(applied))
    if settings.using_dev_secret:
        logging.getLogger("studymate").warning(
            "STUDYMATE_JWT_SECRET is the development default. Set a real secret before deploying."
        )

    register_error_handlers(app)
    app.include_router(router)
    # The page's own assets: the self-hosted Cairo font, so it renders the same
    # with no internet.
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    return app
