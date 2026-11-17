"""Optional Telegram notifications about publication results."""

import logging

from app.core.config import settings
from app.core.i18n import translate
from app.integrations.telegram import TelegramError, TelegramNotifier
from app.services.language import background_language

logger = logging.getLogger(__name__)


def telegram_configured() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID)


def send_telegram(text: str) -> None:
    """Send a message; raises TelegramError. For explicit user actions."""

    if not telegram_configured():
        raise TelegramError(
            "Telegram не налаштовано: вкажи TELEGRAM_BOT_TOKEN і TELEGRAM_CHAT_ID у .env."
        )
    TelegramNotifier(settings.TELEGRAM_BOT_TOKEN, settings.TELEGRAM_CHAT_ID).send(
        translate(text, background_language())
    )


def notify(text: str) -> None:
    """Best-effort notification: never fails the caller."""

    if not telegram_configured():
        return
    try:
        send_telegram(text)
    except TelegramError as exc:
        logger.warning("Telegram notification failed: %s", exc)
