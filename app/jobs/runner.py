import asyncio
import functools
import logging

from app.core.config import settings
from app.jobs.publication_worker import (
    process_due_publications,
    recover_interrupted_publications,
)
from app.services.funpay_publisher import make_funpay_publisher
from app.services.notifications import notify

logger = logging.getLogger(__name__)


async def publication_worker_loop() -> None:
    interval = settings.PUBLICATION_WORKER_INTERVAL_SECONDS
    batch_size = settings.PUBLICATION_WORKER_BATCH_SIZE

    if interval < 1:
        raise ValueError(
            "PUBLICATION_WORKER_INTERVAL_SECONDS must be >= 1."
        )

    if batch_size < 1:
        raise ValueError(
            "PUBLICATION_WORKER_BATCH_SIZE must be >= 1."
        )

    if not settings.FUNPAY_GOLDEN_KEY:
        logger.warning(
            "FUNPAY_GOLDEN_KEY is not set: publication tasks stay pending."
        )
        publisher = None
    else:
        publisher = make_funpay_publisher(settings.FUNPAY_GOLDEN_KEY)

    process = functools.partial(
        process_due_publications,
        publisher=publisher,
        limit=batch_size,
        max_attempts=settings.PUBLICATION_MAX_ATTEMPTS,
        retry_delay_seconds=settings.PUBLICATION_RETRY_DELAY_SECONDS,
        delay_between_seconds=settings.PUBLICATION_DELAY_BETWEEN_SECONDS,
        notify=notify,
    )

    recovered = await asyncio.to_thread(recover_interrupted_publications)
    if recovered:
        logger.warning(
            "Marked %s interrupted publication task(s) as failed.",
            recovered,
        )

    logger.info(
        "Publication worker started: interval=%s seconds, batch_size=%s",
        interval,
        batch_size,
    )

    while True:
        try:
            # Виконуємо синхронну роботу з БД і FunPay поза event loop.
            processed = await asyncio.to_thread(process)

            if processed:
                logger.info(
                    "Publication worker processed %s task(s).",
                    processed,
                )

        except asyncio.CancelledError:
            logger.info("Publication worker is stopping.")
            raise

        except Exception:
            logger.exception("Error in publication worker cycle.")

        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            logger.info("Publication worker is stopping.")
            raise
