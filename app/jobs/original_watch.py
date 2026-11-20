"""Background loop that watches the originals of copied lots."""

import asyncio
import logging

from app.core.config import settings
from app.db.session import SessionLocal
from app.integrations.funpay.client import FunPayClient
from app.jobs.guard import CycleGuard
from app.services import original_watch
from app.services.rate_limit import RateLimitBackoff
from app.services.notifications import notify

logger = logging.getLogger(__name__)

_backoff = RateLimitBackoff()


def _mode() -> str:
    with SessionLocal() as db:
        return original_watch.get_mode(db)


def run_once(golden_key: str) -> original_watch.WatchResult:
    with SessionLocal() as db, FunPayClient(golden_key) as client:
        return original_watch.run_pass(db, client, notify)


async def original_watch_loop() -> None:
    if not settings.FUNPAY_GOLDEN_KEY:
        logger.warning("FUNPAY_GOLDEN_KEY is not set: the original watch is not started.")
        return
    tick = max(1, settings.ORIGINAL_WATCH_TICK_SECONDS)
    batch_size = max(1, min(1000, settings.ORIGINAL_WATCH_BATCH_SIZE))
    guard = CycleGuard("Original watch", settings.BACKGROUND_CYCLE_TIMEOUT_SECONDS)
    await asyncio.sleep(max(0, settings.BACKGROUND_START_STAGGER_SECONDS))
    logger.info("Original watch loop started (idle until a mode is chosen in Settings).")
    while True:
        pause = tick
        try:
            # No FunPay session is opened while the watch is off.
            if await asyncio.to_thread(_mode) != "off":
                result = await guard.run(run_once, settings.FUNPAY_GOLDEN_KEY)
                if result is None:  # the previous pass is still running
                    await asyncio.sleep(pause)
                    continue
                noteworthy = (result.suspect or result.gone or result.replaced or result.unknown
                              or result.notes or result.rate_limited or result.anomaly)
                if result.checked and not noteworthy:
                    logger.debug("Original watch: checked %s, all alive.", result.checked)
                elif result.checked or result.notes:
                    logger.info(
                        "Original watch: checked %s, alive %s, suspect %s, gone %s, replaced %s%s",
                        result.checked, result.alive, result.suspect, result.gone, result.replaced,
                        f" ({'; '.join(result.notes)})" if result.notes else "",
                    )
                if result.rate_limited:
                    pause = _backoff.next_pause().total_seconds()
                elif result.checked >= batch_size:
                    # A full batch means the due queue may still have work.
                    # Continue promptly; per-request pacing remains enforced.
                    pause = 0.1
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in original watch cycle.")
        await asyncio.sleep(pause)
