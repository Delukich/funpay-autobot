import asyncio
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.telegram.keyboards import LANGUAGE_BUTTON, main_menu, original_matches_keyboard
from app.telegram.originals import (
    get_original_details_for_draft,
    search_originals,
)
from app.telegram.security import AccessMiddleware
from app.telegram.translation import switch_language, variants
from app.telegram.states import OriginalsStates

router = Router()
router.message.middleware(AccessMiddleware())
router.callback_query.middleware(AccessMiddleware())


@router.message(CommandStart())
async def start_handler(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Вітаю! Це FunPay AutoBot.\n\nОберіть потрібну функцію:",
        reply_markup=main_menu(),
    )


@router.message(Command("language"))
@router.message(F.text == LANGUAGE_BUTTON)
async def language_handler(message: Message, state: FSMContext):
    """Switch the interface language of the bot (and of the web panel)."""
    await state.clear()
    language = await asyncio.to_thread(switch_language)
    await message.answer(
        "✅ Мова: українська" if language == "uk" else "✅ Language: English",
        reply_markup=main_menu(),
    )


@router.message(Command("cancel"))
async def cancel_handler(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Дію скасовано. Оберіть функцію в меню.",
        reply_markup=main_menu(),
    )


@router.message(F.text.in_(variants("🔎 Знайти оригінал")))
async def originals_menu_handler(message: Message, state: FSMContext):
    await state.set_state(OriginalsStates.waiting_for_title)
    await message.answer(
        "Надішліть назву вашого оголошення так, як вона відображається на FunPay.\n\n"
        "Для скасування введіть /cancel."
    )


@router.message(OriginalsStates.waiting_for_title)
async def originals_search_handler(message: Message, state: FSMContext):
    title = (message.text or "").strip()

    if not title:
        await message.answer("Надішліть текстову назву оголошення.")
        return

    await message.answer("Шукаю відповідні оголошення...")

    try:
        matches = await search_originals(title)
    except Exception:
        await message.answer(
            "Не вдалося виконати пошук. Перевірте підключення до бази даних і спробуйте пізніше."
        )
        return

    if not matches:
        await message.answer(
            "Збігів не знайдено. Спробуйте надіслати інший варіант назви.",
            reply_markup=main_menu(),
        )
        return

    await state.clear()

    labels = {
        "exact": "Точний збіг",
        "with_params": "Збіг із параметрами",
        "similar": "Схожий збіг",
    }

    lines = ["Знайдено збіги:\n"]

    for index, match in enumerate(matches, start=1):
        lines.append(
            f"{index}. {match.draft.title}\n"
            f"   Тип: {labels.get(match.match, match.match)}\n"
            f"   Відповідність: {match.score:.0%}\n"
            f"   ID оригіналу: {match.draft.source_offer_id}"
        )

    await message.answer(
        "\n\n".join(lines),
        reply_markup=original_matches_keyboard(matches),
    )


# «⚙️ Автокопіювання» lives in app/telegram/auto_copy_handlers.py.


@router.callback_query(F.data.startswith("orig:"))
async def original_details_handler(callback: CallbackQuery):
    await callback.answer()

    try:
        draft_id = int(callback.data.split(":", 1)[1])
        details = await get_original_details_for_draft(draft_id)
    except ValueError as exc:
        await callback.message.answer(str(exc))
        return
    except Exception:
        await callback.message.answer(
            "\u041d\u0435 \u0432\u0434\u0430\u043b\u043e\u0441\u044f \u043e\u0442\u0440\u0438\u043c\u0430\u0442\u0438 \u0434\u0430\u043d\u0456 \u0437 FunPay. "
            "\u041f\u0435\u0440\u0435\u0432\u0456\u0440\u0442\u0435 \u043f\u0456\u0434\u043a\u043b\u044e\u0447\u0435\u043d\u043d\u044f \u0442\u0430 \u0441\u043f\u0440\u043e\u0431\u0443\u0439\u0442\u0435 \u043f\u0456\u0437\u043d\u0456\u0448\u0435."
        )
        return

    def safe(value):
        return escape(str(value)) if value is not None else "\u2014"

    title = details.get("title") or "\u041e\u0440\u0438\u0433\u0456\u043d\u0430\u043b\u044c\u043d\u0435 \u043e\u0433\u043e\u043b\u043e\u0448\u0435\u043d\u043d\u044f"
    status_text = (
        "\u0414\u043e\u0441\u0442\u0443\u043f\u043d\u0435"
        if details["available"]
        else "\u041d\u0435\u0434\u043e\u0441\u0442\u0443\u043f\u043d\u0435 \u0430\u0431\u043e \u0432\u0438\u0434\u0430\u043b\u0435\u043d\u0435"
    )

    lines = [
        f"<b>{safe(title[:200])}</b>",
        "",
        f"\u0421\u0442\u0430\u0442\u0443\u0441: {status_text}",
        f"\u041f\u0440\u043e\u0434\u0430\u0432\u0435\u0446\u044c: {safe(details.get('seller'))}",
    ]

    if details.get("seller_url"):
        lines[-1] += (
            f' - <a href="{safe(details["seller_url"])}">'
            "\u041f\u0440\u043e\u0444\u0456\u043b\u044c</a>"
        )

    if details.get("price") is not None:
        lines.append(
            f"\u0426\u0456\u043d\u0430: {safe(details['price'])} "
            f"{safe(details.get('currency'))}"
        )

    if details.get("amount"):
        lines.append(f"\u041a\u0456\u043b\u044c\u043a\u0456\u0441\u0442\u044c: {safe(details['amount'])}")

    delivery = (
        "\u0422\u0430\u043a" if details["auto_delivery"] else "\u041d\u0456"
    )
    lines.append(
        f"\u0410\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u043d\u0430 \u0434\u043e\u0441\u0442\u0430\u0432\u043a\u0430: {delivery}"
    )

    if details.get("params"):
        lines.extend(["", "<b>\u041f\u0430\u0440\u0430\u043c\u0435\u0442\u0440\u0438:</b>"])
        for key, value in list(details["params"].items())[:15]:
            lines.append(f"- {safe(key)}: {safe(str(value)[:150])}")

    short_description = details.get("short_description") or ""
    description = details.get("description") or ""

    if short_description:
        lines.extend([
            "",
            "<b>\u041a\u043e\u0440\u043e\u0442\u043a\u0438\u0439 \u043e\u043f\u0438\u0441:</b>",
            safe(short_description[:400]),
        ])

    if description:
        lines.extend([
            "",
            "<b>\u041e\u043f\u0438\u0441:</b>",
            safe(description[:900]),
        ])

    lines.extend([
        "",
        f'<a href="{safe(details["url"])}">'
        "\u0412\u0456\u0434\u043a\u0440\u0438\u0442\u0438 \u043e\u0440\u0438\u0433\u0456\u043d\u0430\u043b \u043d\u0430 FunPay</a>",
    ])

    text = "\n".join(lines)

    if len(text) > 4000:
        text = "\n".join(lines[:10] + [
            "",
            f'<a href="{safe(details["url"])}">'
            "\u0412\u0456\u0434\u043a\u0440\u0438\u0442\u0438 \u043e\u0440\u0438\u0433\u0456\u043d\u0430\u043b \u043d\u0430 FunPay</a>",
        ])

    await callback.message.answer(
        text,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )

    for image_url in details.get("images", [])[:5]:
        try:
            await callback.message.answer_photo(photo=image_url)
        except Exception:
            continue
