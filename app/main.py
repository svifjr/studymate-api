"""ASGI entry point: `uvicorn app.main:app --reload`."""

from __future__ import annotations

from .factory import create_app

app = create_app()
