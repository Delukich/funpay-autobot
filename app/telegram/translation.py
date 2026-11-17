"""Translation of everything the bot sends.

The handlers write their texts in Ukrainian. Outgoing requests pass through a
session middleware that translates the text, the captions and the button labels
into the interface language chosen in the web panel (or with ``/language``).
The reply-keyboard buttons come back as typed text, so handlers compare against
``variants(...)`` instead of a single string.
"""

import asyncio

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from app.core.i18n import SUPPORTED_LANGUAGES, translate
from app.services.language import background_language, save_language

TEXT_FIELDS = ("text", "caption")


def variants(text: str) -> set[str]:
    """The text as the bot shows it in every language (for matching user input)."""
    return {translate(text, language) for language in SUPPORTED_LANGUAGES}


def _markup(markup, language: str):
    if isinstance(markup, InlineKeyboardMarkup):
        rows = [
            [button.model_copy(update={"text": translate(button.text, language)}) for button in row]
            for row in markup.inline_keyboard
        ]
        return markup.model_copy(update={"inline_keyboard": rows})
    if isinstance(markup, ReplyKeyboardMarkup):
        rows = [
            [button.model_copy(update={"text": translate(button.text, language)}) for button in row]
            for row in markup.keyboard
        ]
        update = {"keyboard": rows}
        if markup.input_field_placeholder:
            update["input_field_placeholder"] = translate(markup.input_field_placeholder, language)
        return markup.model_copy(update=update)
    return markup


def translate_method(method, language: str):
    """A copy of the request with its texts and keyboards translated."""
    update = {}
    for field in TEXT_FIELDS:
        value = getattr(method, field, None)
        if isinstance(value, str):
            update[field] = translate(value, language)
    markup = getattr(method, "reply_markup", None)
    if markup is not None:
        update["reply_markup"] = _markup(markup, language)
    return method.model_copy(update=update) if update else method


class TranslationMiddleware(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        language = await asyncio.to_thread(background_language)
        if language != "uk":
            method = translate_method(method, language)
        return await make_request(bot, method)


def switch_language() -> str:
    """Toggle between the supported languages and remember the choice."""
    from app.db.session import SessionLocal

    current = background_language()
    other = next(code for code in SUPPORTED_LANGUAGES if code != current)
    with SessionLocal() as db:
        return save_language(db, other)
