"""Telegram bot: started by the web server (one command for everything) or alone.

    .venv/Scripts/python.exe -m uvicorn app.main:app --port 8000   # server + bot
    .venv/Scripts/python.exe -m app.telegram.main                  # bot only

Telegram lets only ONE process poll a bot: with TELEGRAM_BOT_IN_SERVER=true
(the default) do not also start the bot alone while the server runs.
"""

import asyncio
import logging

from aiogram import Bot, Dispatcher

from app.core.config import settings
from app.telegram.auto_copy_handlers import router as auto_copy_router
from app.telegram.handlers import router

logger = logging.getLogger(__name__)

# Routers can be attached to one dispatcher only, so it is built once per process.
_dispatcher: Dispatcher | None = None


def telegram_configured() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_ALLOWED_USER_IDS)


def runs_in_server() -> bool:
    """Whether the web server starts the bot together with itself."""
    return settings.TELEGRAM_BOT_IN_SERVER and telegram_configured()


def build_dispatcher() -> Dispatcher:
    global _dispatcher
    if _dispatcher is None:
        _dispatcher = Dispatcher()
        # Auto-copy first: its menu button must win over any pending «Знайти оригінал» input.
        _dispatcher.include_router(auto_copy_router)
        _dispatcher.include_router(router)
    return _dispatcher


async def run_bot(handle_signals: bool = True) -> None:
    bot = Bot(token=settings.TELEGRAM_BOT_TOKEN)
    try:
        logger.info("Telegram bot is starting...")
        await build_dispatcher().start_polling(bot, handle_signals=handle_signals)
    finally:
        await bot.session.close()


async def run_in_server() -> None:
    """Background task of the web server: a bot failure never stops the server."""
    try:
        # The server handles Ctrl+C itself; it stops the bot by cancelling this task.
        await run_bot(handle_signals=False)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("Telegram bot stopped with an error; the web server keeps running.")


async def main():
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не налаштовано у .env.")

    if not settings.TELEGRAM_ALLOWED_USER_IDS:
        raise RuntimeError("TELEGRAM_ALLOWED_USER_IDS не налаштовано у .env.")

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if settings.TELEGRAM_BOT_IN_SERVER:
        logger.warning(
            "Бот також запускається разом із вебсервером (TELEGRAM_BOT_IN_SERVER=true). "
            "Якщо сервер зараз працює, Telegram не дасть двом процесам отримувати оновлення."
        )
    await run_bot()


if __name__ == "__main__":
    asyncio.run(main())
