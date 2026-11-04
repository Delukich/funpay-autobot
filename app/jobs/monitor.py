"""Background monitor of the seller's own offers and sales on FunPay."""

import asyncio
import logging

from app.core.config import settings
from app.db.session import SessionLocal
from app.integrations.funpay.account import parse_sales
from app.integrations.funpay.client import FunPayClient
from app.services.account import check_offers, sync_orders
from app.services.notifications import notify

logger = logging.getLogger(__name__)


def run_monitor_once(golden_key: str) -> None:
    with SessionLocal() as db, FunPayClient(golden_key) as client:
        gone = check_offers(db, client, notify)
        orders = sync_orders(db, parse_sales(client.get_sales_page()), notify)

    logger.info(
        "Monitor: %s offer(s) disappeared, %s new sale(s), %s new paid%s.",
        gone,
        orders.new,
        orders.new_paid,
        " (first run, existing sales saved silently)" if orders.baseline else "",
    )


async def monitor_loop() -> None:
    interval = settings.MONITOR_INTERVAL_MINUTES * 60
    if interval < 60:
        raise ValueError("MONITOR_INTERVAL_MINUTES must be >= 1.")

    if not settings.FUNPAY_GOLDEN_KEY:
        logger.warning("FUNPAY_GOLDEN_KEY is not set: the monitor is not started.")
        return

    logger.info("Monitor started: every %s minute(s).", settings.MONITOR_INTERVAL_MINUTES)
    while True:
        try:
            await asyncio.to_thread(run_monitor_once, settings.FUNPAY_GOLDEN_KEY)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in monitor cycle.")

        await asyncio.sleep(interval)
