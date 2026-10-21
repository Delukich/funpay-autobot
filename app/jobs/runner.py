import asyncio
import logging

from app.core.config import settings
from app.jobs.publication_worker import process_due_publications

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

    logger.info(
        "Publication worker started: interval=%s seconds, batch_size=%s",
        interval,
        batch_size,
    )

    while True:
        try:
            # Виконуємо синхронну роботу з БД поза event loop.
            # Без FunPay publisher завдання не змінюються.
            processed = await asyncio.to_thread(
                process_due_publications,
                limit=batch_size,
            )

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
