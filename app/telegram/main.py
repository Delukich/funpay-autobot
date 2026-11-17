"""Telegram bot: started by the web server (one command for everything) or alone.

    .venv/Scripts/python.exe -m uvicorn app.main:app --port 8000   # server + bot
    .venv/Scripts/python.exe -m app.telegram.main                  # bot only

Telegram lets only ONE process poll a bot: with TELEGRAM_BOT_IN_SERVER=true
(the default) do not also start the bot alone while the server runs.
"""

import asyncio
from contextlib import contextmanager
import hashlib
import logging
import os
from pathlib import Path
import tempfile
import threading

from aiogram import Bot, Dispatcher

from app.core.config import settings
from app.telegram.auto_copy_handlers import router as auto_copy_router
from app.telegram.handlers import router
from app.telegram.translation import TranslationMiddleware

logger = logging.getLogger(__name__)

# Routers can be attached to one dispatcher only, so it is built once per process.
_dispatcher: Dispatcher | None = None
_polling_process_lock = threading.Lock()


class TelegramPollingConflict(RuntimeError):
    """This token already has a polling process in the current installation."""


@contextmanager
def _claim_polling_process(token: str):
    """Cross-process, token-scoped lock; OS releases it if the bot crashes."""
    if not _polling_process_lock.acquire(blocking=False):
        raise TelegramPollingConflict("Telegram polling уже запущений у цьому процесі.")

    stream = None
    locked = False
    try:
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()[:24]
        lock_path = Path(tempfile.gettempdir()) / f"funpay-telegram-{token_hash}.lock"
        stream = lock_path.open("a+b")
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as exc:
            raise TelegramPollingConflict(
                "Інший процес уже опитує Telegram для цього токена. "
                "Зупини його або вимкни Telegram у сервері перед окремим запуском."
            ) from exc
        yield
    finally:
        if stream is not None:
            if locked:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                except OSError:
                    logger.exception("Could not release Telegram polling lock file")
            stream.close()
        _polling_process_lock.release()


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
    try:
        with _claim_polling_process(settings.TELEGRAM_BOT_TOKEN):
            bot = Bot(token=settings.TELEGRAM_BOT_TOKEN)
            bot.session.middleware(TranslationMiddleware())
            try:
                logger.info("Telegram bot is starting...")
                await build_dispatcher().start_polling(bot, handle_signals=handle_signals)
            finally:
                await bot.session.close()
    except TelegramPollingConflict as exc:
        logger.error("Telegram polling was not started: %s", exc)
        raise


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
