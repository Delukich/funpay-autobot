"""The interface language: saved choice, request preference and background code."""

import logging
import threading
import time

from sqlalchemy.orm import Session

from app.core.i18n import (
    DEFAULT_LANGUAGE,
    language_from_header,
    normalize_language,
)
from app.db.models import AppSettings

logger = logging.getLogger(__name__)

LANGUAGE_COOKIE = "lang"
_CACHE_SECONDS = 15
_lock = threading.Lock()
_cached: tuple[float, str | None] = (0.0, None)


def saved_language(db: Session) -> str | None:
    app = db.get(AppSettings, 1)
    return normalize_language(app.language) if app else None


def save_language(db: Session, language: str) -> str:
    code = normalize_language(language)
    if code is None:
        raise ValueError("Unsupported language")
    app = db.get(AppSettings, 1)
    if app is None:
        app = AppSettings(id=1)
        db.add(app)
    app.language = code
    db.commit()
    global _cached
    with _lock:
        _cached = (time.monotonic(), code)
    return code


def _saved_from_database() -> str | None:
    """The saved language, read with its own session (None when unavailable)."""
    try:
        from app.db.session import SessionLocal

        with SessionLocal() as db:
            return saved_language(db)
    except Exception:  # a missing database must not break a page or a notification
        logger.debug("Could not read the interface language", exc_info=True)
        return None


def background_language() -> str:
    """Language for code without a request (Telegram bot, notifications)."""
    global _cached
    with _lock:
        stamp, value = _cached
    if value is not None and time.monotonic() - stamp < _CACHE_SECONDS:
        return value
    code = _saved_from_database() or DEFAULT_LANGUAGE
    with _lock:
        _cached = (time.monotonic(), code)
    return code


def request_language(cookie: str | None, accept_language: str | None) -> str:
    """Cookie, then the saved choice, then the browser preference."""
    code = normalize_language(cookie)
    if code:
        return code
    return _saved_from_database() or language_from_header(accept_language)
