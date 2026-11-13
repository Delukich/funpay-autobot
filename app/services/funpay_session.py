"""Is the FunPay session (FUNPAY_GOLDEN_KEY) still logged in?

FunPay serves a login page (HTTP 200) instead of an error when the key has
expired or the user logged out. Without a check, background jobs would read
"no own offers" and mark every lot as vanished, or fail with HTTP 403 on every
publish attempt. Jobs that depend on being logged in call ensure() first.

A confirmed result is cached for a few minutes; a network failure is "unknown"
(the job just skips this round) and never counts as a logged-out session.
"""

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from app.integrations.funpay.client import FunPayClient

logger = logging.getLogger(__name__)

OK_TTL_SECONDS = 300
BAD_TTL_SECONDS = 60

MESSAGE = (
    "Сесія FunPay недійсна (ключ FUNPAY_GOLDEN_KEY протермінований або ти вийшов з акаунта). "
    "Увійди на funpay.com у браузері, скопіюй свіже значення cookie golden_key у .env і перезапусти застосунок."
)

_lock = threading.Lock()
_ok: bool | None = None
_checked: float = 0.0
_checked_at: datetime | None = None
_alerted = False


def reset() -> None:
    global _ok, _checked, _checked_at, _alerted
    with _lock:
        _ok, _checked, _checked_at, _alerted = None, 0.0, None, False


def status() -> dict:
    """For the UI: ok is True / False / None (not checked yet)."""
    with _lock:
        return {"ok": _ok, "checked_at": _checked_at, "message": MESSAGE if _ok is False else None}


def record(authenticated: bool) -> None:
    """Remember a result obtained elsewhere (e.g. the Settings connection check)."""
    global _ok, _checked, _checked_at, _alerted
    with _lock:
        _ok, _checked, _checked_at = authenticated, time.monotonic(), datetime.now(timezone.utc)
        if authenticated:
            _alerted = False


def ensure(client: FunPayClient, notify: Callable[[str], None] | None = None) -> bool:
    """True only when FunPay confirmed the session is logged in."""
    global _alerted
    with _lock:
        age = time.monotonic() - _checked
        if _ok is True and age < OK_TTL_SECONDS:
            return True
        if _ok is False and age < BAD_TTL_SECONDS:
            return False
    try:
        authenticated = client.get_account_info().authenticated
    except Exception as exc:  # FunPay unreachable / page not understood: unknown
        logger.warning("FunPay session check failed: %s", type(exc).__name__)
        return False
    record(authenticated)
    if not authenticated:
        logger.warning(MESSAGE)
        with _lock:
            first = not _alerted
            _alerted = True
        if first and notify:
            notify(f"⚠️ {MESSAGE}")
    return authenticated
