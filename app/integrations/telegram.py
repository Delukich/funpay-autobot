"""Telegram Bot API client for notifications (sendMessage only).

https://core.telegram.org/bots/api#sendmessage — POST
https://api.telegram.org/bot<token>/sendMessage with chat_id and text;
the response is {"ok": true, ...} or {"ok": false, "description": ...}.
"""

import logging
import re

import httpx


API_URL = "https://api.telegram.org"
TOKEN_IN_URL = re.compile(r"/bot[^/\s]+/")
MAX_MESSAGE_LENGTH = 4096


class TelegramError(Exception):
    pass


class _RedactBotToken(logging.Filter):
    """httpx logs request URLs, and the Bot API puts the token in the URL."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = tuple(
                TOKEN_IN_URL.sub("/bot***/", str(arg)) if "api.telegram.org" in str(arg) else arg
                for arg in record.args
            )
        return True


logging.getLogger("httpx").addFilter(_RedactBotToken())


class TelegramNotifier:
    def __init__(
        self,
        token: str,
        chat_id: str,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ):
        if not token or not chat_id:
            raise ValueError("Telegram token and chat ID are required.")
        self._token = token.strip()
        self._chat_id = str(chat_id).strip()
        self._timeout = timeout
        self._transport = transport

    def send(self, text: str) -> None:
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                response = client.post(
                    f"{API_URL}/bot{self._token}/sendMessage",
                    json={
                        "chat_id": self._chat_id,
                        "text": text[:MAX_MESSAGE_LENGTH],
                        "disable_web_page_preview": True,
                    },
                )
        except httpx.HTTPError as exc:
            raise TelegramError(f"Немає зв'язку з Telegram: {type(exc).__name__}.") from None

        try:
            data = response.json()
        except ValueError:
            data = {}

        if response.status_code != 200 or not data.get("ok"):
            description = data.get("description") or f"HTTP {response.status_code}"
            raise TelegramError(f"Telegram відхилив повідомлення: {description}")
