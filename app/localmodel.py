"""The local model switch: on, off, and exactly what is missing when it is off.

The app works with no model at all, and it says so. When a model is running the
same switch turns it on for answers, translations and quizzes. The choice is
stored in the database, so it survives a restart, and the probe reports what it
found on the machine rather than guessing.
"""

from __future__ import annotations

import json
import sqlite3
import urllib.error
import urllib.request

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434/v1"
DEFAULT_OLLAMA_MODEL = "llama3.2:3b"

# Why the model is not usable, in a code the interface translates.
MODE_MODEL = "local_model"
MODE_BUILT_IN = "built_in"

REASON_OFF = "off"
REASON_UNREACHABLE = "ollama_not_running"
REASON_MODEL_MISSING = "model_not_pulled"
REASON_READY = "ready"
REASON_ERROR = "provider_error"


def _base_name(model: str) -> str:
    return model.split(":", 1)[0].strip().lower()


def probe(base_url: str, model: str, timeout_seconds: float = 2.5) -> dict:
    """Ask Ollama what it has. Never raises: an unreachable port is an answer."""
    url = base_url.rstrip("/") + "/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout_seconds) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return {
            "reachable": False,
            "models": [],
            "model_installed": False,
            "detail": f"Ollama answered HTTP {exc.code} at {url}.",
        }
    except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
        return {
            "reachable": False,
            "models": [],
            "model_installed": False,
            "detail": f"Nothing is listening at {url} ({exc}).",
        }
    except (ValueError, OSError) as exc:
        return {
            "reachable": False,
            "models": [],
            "model_installed": False,
            "detail": f"Could not read the reply from {url} ({exc}).",
        }

    entries = payload.get("data") if isinstance(payload, dict) else None
    models = []
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                models.append(entry["id"])
    wanted = _base_name(model)
    installed = any(_base_name(item) == wanted for item in models)
    return {
        "reachable": True,
        "models": models,
        "model_installed": installed,
        "detail": f"Ollama is running at {base_url}.",
    }


def load_overrides(conn: sqlite3.Connection) -> dict:
    """Stored provider settings, ready to apply on top of the environment."""
    try:
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    except sqlite3.OperationalError:
        return {}
    stored = {row["key"]: row["value"] for row in rows}
    if stored.get("answer_provider") not in ("ollama", "openai"):
        return {}
    overrides = {"answer_provider": stored["answer_provider"]}
    if stored.get("llm_model"):
        overrides["llm_model"] = stored["llm_model"]
    if stored.get("llm_base_url"):
        overrides["llm_base_url"] = stored["llm_base_url"]
    return overrides


def save_overrides(conn: sqlite3.Connection, values: dict) -> None:
    for key, value in values.items():
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
    conn.commit()


def clear_overrides(conn: sqlite3.Connection) -> None:
    conn.execute(
        "DELETE FROM app_settings WHERE key IN ('answer_provider', 'llm_model', 'llm_base_url')"
    )
    conn.commit()


def status(settings, overrides: dict | None = None) -> dict:
    """What the page needs to show the switch honestly."""
    provider = settings.answer_provider
    base_url = settings.llm_base_url
    model = settings.llm_model
    if provider == "extractive":
        return {
            "mode": MODE_BUILT_IN,
            "provider": provider,
            "model": None,
            "base_url": base_url,
            "reachable": False,
            "model_installed": False,
            "reason": REASON_OFF,
            "detail": (
                "The built-in reader quotes your PDF and needs no model. "
                "Start Ollama to turn on generated answers and translation."
            ),
        }
    checked = probe(base_url, model)
    if not checked["reachable"]:
        reason = REASON_UNREACHABLE
    elif not checked["model_installed"]:
        reason = REASON_MODEL_MISSING
    else:
        reason = REASON_READY
    return {
        "mode": MODE_MODEL,
        "provider": provider,
        "model": model,
        "base_url": base_url,
        "reachable": checked["reachable"],
        "model_installed": checked["model_installed"],
        "reason": reason,
        "detail": checked["detail"],
        "models": checked["models"][:20],
    }
