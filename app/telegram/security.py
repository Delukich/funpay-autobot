from aiogram import BaseMiddleware
from aiogram.types import Message, CallbackQuery
from typing import Any, Awaitable, Callable

from app.core.config import settings


def is_allowed_user(user_id: int | None) -> bool:
    if user_id is None or not settings.TELEGRAM_ALLOWED_USER_IDS:
        return False

    allowed_ids = {
        value.strip()
        for value in settings.TELEGRAM_ALLOWED_USER_IDS.split(",")
        if value.strip()
    }

    return str(user_id) in allowed_ids


class AccessMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)

        if not is_allowed_user(user.id if user else None):
            if isinstance(event, Message):
                await event.answer(
                    "Доступ заборонено. Ваш Telegram ID не має дозволу керувати ботом."
                )
            elif isinstance(event, CallbackQuery):
                await event.answer("Доступ заборонено.", show_alert=True)
            return None

        return await handler(event, data)
