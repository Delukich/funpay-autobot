
import asyncio
import logging

from app.core.config import settings

logger = logging.getLogger(__name__)


async def publication_worker_loop() -> None:
    interval = settings.PUBLICATION_WORKER_INTERVAL_SECONDS

    if interval < 1:
        raise ValueError(
            "PUBLICATION_WORKER_INTERVAL_SECONDS повинен бути >= 1."
        )

    logger.info("Publication worker запущений.")

    while True:
        try:
            # Реальний обробник буде підключений після інтеграції FunPay.
            # Поки що завдання не змінюються.
            await asyncio.sleep(interval)

        except asyncio.CancelledError:
            logger.info("Publication worker зупиняється.")
            raise

        except Exception:
            logger.exception("Помилка циклу publication worker.")
            await asyncio.sleep(interval)
