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
# One "logged out" page is not proof: FunPay sometimes serves the anonymous
# page to a valid session. Only a few such answers in a row count (and alert).
CONFIRM_CHECKS = 2
CONFIRM_DELAY_SECONDS = 3.0

MESSAGE = (
    "FunPay кілька разів поспіль показав сторінку без входу в акаунт. Або ключ FUNPAY_GOLDEN_KEY протермінувався, "
    "або FunPay тимчасово не впізнав сесію. Натисни «Перевірити з'єднання» в Налаштуваннях: якщо входу справді немає, "
    "скопіюй свіже значення cookie golden_key з funpay.com у .env і перезапусти застосунок."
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
        for _ in range(0 if authenticated else CONFIRM_CHECKS):
            time.sleep(CONFIRM_DELAY_SECONDS)
            authenticated = client.get_account_info().authenticated
            if authenticated:
                logger.info("FunPay showed a logged-out page once, but the session is fine.")
                break
    except Exception as exc:  # FunPay unreachable / page not understood: unknown
        logger.warning("FunPay session check failed: %s", type(exc).__name__)
        return False
    record(authenticated)
    if not authenticated:
        logger.warning("FunPay session appears unauthenticated after repeated checks.")
        with _lock:
            first = not _alerted
            _alerted = True
        if first and notify:
            notify(f"⚠️ {MESSAGE}")
    return authenticated
