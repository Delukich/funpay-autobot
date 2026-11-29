"""Background monitor of the seller's own offers and sales on FunPay."""

import asyncio
import logging

from app.core.config import settings
from app.db.session import SessionLocal
from app.integrations.funpay.account import parse_sales
from app.integrations.funpay.client import FunPayClient
from app.jobs.guard import CycleGuard
from app.services import funpay_session
from app.services.funpay_publisher import TransientPublishError, funpay_errors
from app.services.account import check_offers, sync_orders
from app.services.notifications import notify

logger = logging.getLogger(__name__)


def run_monitor_once(golden_key: str) -> None:
    with SessionLocal() as db, FunPayClient(golden_key) as client:
        if not funpay_session.ensure(client, notify):
            # A login page reads as "no offers": every lot would look vanished.
            logger.warning("Monitor skipped: could not confirm the FunPay session (no connection, or logged out).")
            return
        try:
            gone = check_offers(db, client, notify)
            with funpay_errors():
                sales_page = client.get_sales_page()
            orders = sync_orders(db, parse_sales(sales_page), notify)
        except TransientPublishError as exc:
            # 429 / FunPay hiccup: nothing is lost, the next cycle tries again.
            detail = exc.diagnostic_detail()
            logger.warning("Monitor skipped this cycle after a FunPay request failure: %s", detail)
            return

    logger.info(
        "Monitor: %s offer(s) disappeared, %s new sale(s), %s new paid%s.",
        gone,
        orders.new,
        orders.new_paid,
        " (first run, existing sales saved silently)" if orders.baseline and orders.new else "",
    )


async def monitor_loop() -> None:
    interval = settings.MONITOR_INTERVAL_MINUTES * 60
    if interval < 60:
        raise ValueError("MONITOR_INTERVAL_MINUTES must be >= 1.")

    if not settings.FUNPAY_GOLDEN_KEY:
        logger.warning("FUNPAY_GOLDEN_KEY is not set: the monitor is not started.")
        return

    logger.info("Monitor started: every %s minute(s).", settings.MONITOR_INTERVAL_MINUTES)
    guard = CycleGuard("Monitor", settings.BACKGROUND_CYCLE_TIMEOUT_SECONDS)
    while True:
        try:
            await guard.run(run_monitor_once, settings.FUNPAY_GOLDEN_KEY)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in monitor cycle.")

        await asyncio.sleep(interval)
