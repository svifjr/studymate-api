"""Interface strings for the web UI, in English, Arabic, Spanish and French.

The API answers are quoted from the student's own PDFs, so they stay in the
language of the document unless a local model is running to translate them.
Everything the interface itself says is translated here, one file per language
so the four stay easy to compare. A test checks that all four carry the same
keys with no blank values.
"""

from __future__ import annotations

from .strings_ar import STRINGS as _AR
from .strings_en import STRINGS as _EN
from .strings_es import STRINGS as _ES
from .strings_fr import STRINGS as _FR

SUPPORTED_LANGUAGES: dict[str, dict[str, str]] = {
    "en": {"name": "English", "native": "English", "dir": "ltr", "short": "EN"},
    "ar": {"name": "Arabic", "native": "العربية", "dir": "rtl", "short": "ع"},
    "es": {"name": "Spanish", "native": "Español", "dir": "ltr", "short": "ES"},
    "fr": {"name": "French", "native": "Français", "dir": "ltr", "short": "FR"},
}

DEFAULT_LANGUAGE = "en"

TRANSLATIONS: dict[str, dict[str, str]] = {
    "en": _EN,
    "ar": _AR,
    "es": _ES,
    "fr": _FR,
}


def strings(language: str) -> dict[str, str]:
    """The strings for one language, falling back to the default."""
    return TRANSLATIONS.get(language, TRANSLATIONS[DEFAULT_LANGUAGE])


def ui_config() -> dict:
    """What the page needs to render itself in any supported language."""
    return {
        "default_language": DEFAULT_LANGUAGE,
        "languages": [
            {"code": code, **info} for code, info in SUPPORTED_LANGUAGES.items()
        ],
        "strings": TRANSLATIONS,
    }
