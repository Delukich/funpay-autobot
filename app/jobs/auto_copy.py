"""Background loop of the auto-copy campaign (see app/services/auto_copy.py).

It runs whenever FUNPAY_GOLDEN_KEY is set and does nothing until auto-copy is
switched on in the UI, so it can be turned on and off without a restart.
"""

import asyncio
import logging
import re

from app.core.config import settings
from app.db.session import SessionLocal
from app.integrations.funpay.client import FunPayClient
from app.jobs.guard import CycleGuard
from app.services import publish_pacing
from app.services.auto_copy import run_auto_copy_once

logger = logging.getLogger(__name__)

_last_kind: str | None = None


def _english_outcome(outcome: str) -> str:
    prefix = "waiting: "
    if outcome.startswith(prefix):
        reason = outcome[len(prefix):]
        english_reason = publish_pacing.english_blocking_reason(reason)
        if english_reason is not None:
            return f"waiting: {english_reason}"
    return outcome


def _log_outcome(outcome: str) -> None:
    logger.info("Auto-copy: %s", _english_outcome(outcome))


def run_once(golden_key: str) -> str:
    with SessionLocal() as db, FunPayClient(golden_key) as client:
        return run_auto_copy_once(db, client)


def _is_enabled() -> bool:
    from app.db.models import AppSettings

    with SessionLocal() as db:
        app = db.get(AppSettings, 1)
        return bool(app and app.auto_copy_enabled)


async def auto_copy_loop() -> None:
    global _last_kind
    if not settings.FUNPAY_GOLDEN_KEY:
        logger.warning("FUNPAY_GOLDEN_KEY is not set: auto-copy is not started.")
        return
    interval = max(5, settings.AUTO_COPY_TICK_SECONDS)
    # Last of the three background jobs to start (see BACKGROUND_START_STAGGER_SECONDS).
    await asyncio.sleep(max(0, 2 * settings.BACKGROUND_START_STAGGER_SECONDS))
    logger.info("Auto-copy loop started (checks every %s s).", interval)
    guard = CycleGuard("Auto-copy", settings.BACKGROUND_CYCLE_TIMEOUT_SECONDS)
    while True:
        try:
            # Do not open a FunPay session while auto-copy is switched off.
            if not guard.busy and await asyncio.to_thread(_is_enabled):
                outcome = await guard.run(run_once, settings.FUNPAY_GOLDEN_KEY)
                kind = re.sub(r"\d+", "N", outcome) if outcome is not None else None
                if kind is not None and kind != _last_kind:
                    _log_outcome(outcome)
                    _last_kind = kind
            elif guard.busy:
                guard._report()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in auto-copy cycle.")
        await asyncio.sleep(interval)
