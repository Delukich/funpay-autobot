"""Telegram menu of the auto-copy queue («⚙️ Автокопіювання»).

All changes go through app/telegram/auto_copy.py, i.e. the same functions as
the web panel. Callback data: "ac:<action>[:<args>]" (see keyboards.py).
"""

import logging
import re
from types import SimpleNamespace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.db.models.auto_copy import (
    AUTO_COPY_ACTIVE,
    AUTO_COPY_DONE,
    AUTO_COPY_ERROR,
    AUTO_COPY_EXHAUSTED,
    AUTO_COPY_LIMIT,
)
from app.telegram import auto_copy as service
from app.telegram.auto_copy import AutoCopyActionError
from app.telegram.keyboards import (
    AUTO_COPY_PREFIX,
    MULTIPLIER_PRESETS,
    PACING_FIELD_CODES,
    auto_copy_multiplier_input_keyboard,
    auto_copy_multiplier_keyboard,
    auto_copy_pacing_input_keyboard,
    auto_copy_pacing_keyboard,
    CRITERIA_FLAGS,
    CRITERIA_NUMBER_FIELDS,
    SORT_OPTIONS,
    auto_copy_blocklist_keyboard,
    auto_copy_confirm_keyboard,
    auto_copy_criteria_keyboard,
    auto_copy_criteria_value_keyboard,
    auto_copy_sort_keyboard,
    criteria_value_text,
    auto_copy_add_confirm_keyboard,
    auto_copy_back_keyboard,
    auto_copy_cancel_add_keyboard,
    auto_copy_categories_keyboard,
    auto_copy_category_keyboard,
    auto_copy_delete_confirm_keyboard,
    auto_copy_enable_confirm_keyboard,
    auto_copy_games_keyboard,
    auto_copy_menu_keyboard,
    auto_copy_new_target_keyboard,
    auto_copy_preview_keyboard,
    auto_copy_subcategories_keyboard,
    auto_copy_target_keyboard,
    main_menu,
)
from app.telegram.keyboards import LANGUAGE_BUTTON
from app.telegram.security import AccessMiddleware
from app.telegram.translation import variants
from app.telegram.states import AutoCopyStates

logger = logging.getLogger(__name__)

router = Router(name="auto_copy")
router.message.middleware(AccessMiddleware())
router.callback_query.middleware(AccessMiddleware())

MENU_BUTTON = "⚙️ Автокопіювання"
FIND_ORIGINAL_BUTTON = "🔎 Знайти оригінал"
# Reply-keyboard buttons and commands are never taken as typed input.
MENU_TEXTS = variants(FIND_ORIGINAL_BUTTON) | variants(MENU_BUTTON) | {LANGUAGE_BUTTON}
PREVIEW_PAGE_SIZE = 5
PREVIEW_MAX = 100
MAX_TARGET = 10000

STATUS_LABELS = {
    AUTO_COPY_ACTIVE: "🟢 активна",
    AUTO_COPY_DONE: "✅ завершена (ціль досягнута)",
    AUTO_COPY_EXHAUSTED: "📭 вичерпана (немає нових лотів)",
    AUTO_COPY_LIMIT: "⛔ ліміт FunPay",
    AUTO_COPY_ERROR: "❗ помилка",
}
CANDIDATE_LABELS = {
    "queued": "🕒 у черзі",
    "copied": "✅ уже скопійовано",
    "skipped": "⏭ пропущено",
    "own": "👤 ваш лот",
}


def _is_input(message: Message) -> bool:
    text = message.text or ""
    return not text.startswith("/") and text not in MENU_TEXTS


# --- texts ------------------------------------------------------------------------

def category_name(entry) -> str:
    return f"{entry.category.game.name} → {entry.category.name}"


def status_label(entry, running: bool = True) -> str:
    """`running` = auto-copy is switched on; an active category only waits otherwise."""
    if not entry.enabled:
        return "⏸ вимкнена"
    if entry.status == AUTO_COPY_ACTIVE and not running:
        return "⏳ готова (автокопіювання вимкнене)"
    return STATUS_LABELS.get(entry.status, entry.status)


def target_label(entry) -> str:
    if entry.target_count is None:
        return f"скопійовано {entry.copied_count}, ціль: до ліміту FunPay"
    return f"скопійовано {entry.copied_count} з {entry.target_count}"


def _when(value: datetime | None) -> str:
    return value.astimezone().strftime("%d.%m %H:%M") if value else "—"


def menu_text(overview, note: str | None = None) -> str:
    enabled_count = sum(1 for item in overview.categories if item.enabled)
    pacing = overview.pacing
    limit = f" / {pacing.daily_limit}" if pacing.daily_limit > 0 else ""
    multiplier = float(overview.price_multiplier)
    lines = [
        "<b>⚙️ Автокопіювання</b>",
        "",
        "Статус: " + ("🟢 увімкнено" if overview.enabled else "⚪️ вимкнено"),
        f"Категорій у черзі: {len(overview.categories)}",
        f"Увімкнених категорій: {enabled_count}",
        f"Опубліковано за 24 год: {pacing.published_last_24h}{limit}",
        "Ціна копії: " + ("як у конкурента" if multiplier == 1 else f"×{multiplier:g}"),
        f"Загальні критерії: {escape(overview.common.criteria)}",
    ]
    if not overview.funpay_configured:
        lines += ["", "⚠️ Ключ FunPay не налаштовано: копіювання не працюватиме."]
    if note:
        lines = [note, ""] + lines
    return "\n".join(lines)


def categories_text(overview, note: str | None = None) -> str:
    lines = [note, ""] if note else []
    lines.append("<b>📋 Черга категорій</b>")
    if not overview.categories:
        lines += ["", "Черга порожня. Додайте категорію кнопкою нижче."]
        return "\n".join(lines)
    lines.append("Категорії обробляються згори донизу.")
    for index, entry in enumerate(overview.categories, start=1):
        lines += [
            "",
            f"{index}. <b>{escape(category_name(entry))}</b>",
            f"    {status_label(entry, overview.enabled)} · {target_label(entry)}",
        ]
    return "\n".join(lines)


def category_text(overview, entry, note: str | None = None) -> str:
    position = next(i for i, item in enumerate(overview.categories, start=1) if item.id == entry.id)
    lines = [note, ""] if note else []
    lines += [
        f"<b>{escape(category_name(entry))}</b>",
        "",
        f"Позиція в черзі: {position} з {len(overview.categories)}",
        f"Статус: {status_label(entry, overview.enabled)}",
        f"Копії: {target_label(entry)}",
        f"Критерії: {escape(entry.criteria)} "
        + ("(власні)" if entry.own_filters else "(загальні)"),
        f"Пропущено непридатних лотів: {entry.skipped_count}",
        f"Останній запуск: {_when(entry.last_run_at)}",
    ]
    if entry.next_try_at:
        lines.append(f"Наступна спроба: {_when(entry.next_try_at)}")
    if entry.last_error:
        lines.append(f"Остання помилка: {escape(entry.last_error[:500])}")
    return "\n".join(lines)


def preview_text(entry, preview, currency: str | None, page: int) -> str:
    start = page * PREVIEW_PAGE_SIZE
    items = preview.items[start:start + PREVIEW_PAGE_SIZE]
    lines = [
        f"<b>👀 {escape(category_name(entry))}</b>",
        "",
        f"Лотів інших продавців: {preview.total}, під критерії підходять: {preview.matched}, "
        f"у черзі на копіювання: {preview.queued}.",
        f"Критерії: {escape(preview.criteria)}",
    ]
    if not items:
        lines += ["", "Немає лотів для показу."]
    for number, item in enumerate(items, start=start + 1):
        state = CANDIDATE_LABELS.get(item.state, item.state)
        if item.state == "queued" and item.queue_number:
            state += f" №{item.queue_number}"
        rating = f"{item.rating}★" if item.rating else "без рейтингу"
        price = f"{item.price:.2f} {currency or ''}".strip() if item.price is not None else "—"
        lines += [
            "",
            f'{number}. <a href="{escape(item.url)}">{escape((item.title or f"#{item.offer_id}")[:150])}</a>',
            f"    {escape(item.seller or '—')} · {rating} · {item.reviews} відгуків",
            f"    {price} · {state}",
        ]
    return "\n".join(lines)


def parse_target(text: str | None) -> int | None:
    """A target of 1..10000 copies, or None if the text is not one."""
    value = (text or "").strip()
    if not value.isdigit():
        return None
    number = int(value)
    return number if 1 <= number <= MAX_TARGET else None


TARGET_HINT = (
    f"Надішліть ціле число від 1 до {MAX_TARGET} або натисніть «♾ До ліміту FunPay» — "
    "тоді бот копіюватиме, доки FunPay дозволяє створювати лоти."
)


# --- showing screens ----------------------------------------------------------------

async def _show(callback: CallbackQuery, text: str, markup) -> None:
    """Replace the menu message in place; send a new one if it cannot be edited."""
    options = {"reply_markup": markup, "parse_mode": "HTML", "disable_web_page_preview": True}
    try:
        await callback.message.edit_text(text, **options)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc):
            return
        await callback.message.answer(text, **options)


async def _show_menu(callback: CallbackQuery, note: str | None = None, overview=None) -> None:
    overview = overview or await service.get_overview()
    await _show(callback, menu_text(overview, note), auto_copy_menu_keyboard(overview.enabled))


async def _show_list(callback: CallbackQuery, note: str | None = None, overview=None) -> None:
    overview = overview or await service.get_overview()
    await _show(callback, categories_text(overview, note), auto_copy_categories_keyboard(overview.categories))


def _category_screen(overview, entry_id: int, note: str | None = None):
    entry = service.find_category(overview, entry_id)
    if entry is None:
        raise AutoCopyActionError("Категорію не знайдено — можливо, її вже видалили.")
    ids = [item.id for item in overview.categories]
    keyboard = auto_copy_category_keyboard(entry, ids[0] == entry.id, ids[-1] == entry.id)
    return category_text(overview, entry, note), keyboard


async def _show_category(callback: CallbackQuery, entry_id: int, note: str | None = None,
                         overview=None) -> None:
    overview = overview or await service.get_overview()
    await _show(callback, *_category_screen(overview, entry_id, note))


# --- entry point ----------------------------------------------------------------------

@router.message(F.text.in_(variants(MENU_BUTTON)))
async def auto_copy_menu_handler(message: Message, state: FSMContext):
    await state.clear()
    try:
        overview = await service.get_overview()
    except AutoCopyActionError as exc:
        await message.answer(exc.message)
        return
    except Exception:
        logger.exception("Telegram: auto-copy status failed")
        await message.answer("Не вдалося отримати стан автокопіювання. Спробуйте пізніше.")
        return
    await message.answer(
        menu_text(overview),
        reply_markup=auto_copy_menu_keyboard(overview.enabled),
        parse_mode="HTML",
    )


# --- typed input ------------------------------------------------------------------------

@router.message(AutoCopyStates.waiting_for_target, _is_input)
async def target_input_handler(message: Message, state: FSMContext):
    target = parse_target(message.text)
    if target is None:
        await message.answer("Некоректне число. " + TARGET_HINT)
        return
    entry_id = (await state.get_data()).get("entry_id")
    await state.clear()
    try:
        overview = await service.set_target(entry_id, target)
        text, keyboard = _category_screen(overview, entry_id, f"🎯 Ціль: {target} копій.")
    except AutoCopyActionError as exc:
        await message.answer(exc.message)
        return
    await message.answer(text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)


@router.message(AutoCopyStates.waiting_for_game_query, _is_input)
async def game_query_handler(message: Message, state: FSMContext):
    query = (message.text or "").strip()
    if len(query) < 2:
        await message.answer("Надішліть щонайменше 2 літери назви гри.")
        return
    try:
        games = await service.find_games(query)
    except AutoCopyActionError as exc:
        await message.answer(exc.message)
        return
    if not games:
        await message.answer(
            "Ігор не знайдено. Спробуйте іншу назву (як на FunPay) або скасуйте.",
            reply_markup=auto_copy_cancel_add_keyboard(),
        )
        return
    await message.answer(
        "Оберіть гру (або надішліть іншу назву):",
        reply_markup=auto_copy_games_keyboard(games),
    )


@router.message(AutoCopyStates.waiting_for_new_target, _is_input)
async def new_target_input_handler(message: Message, state: FSMContext):
    target = parse_target(message.text)
    if target is None:
        await message.answer("Некоректне число. " + TARGET_HINT,
                             reply_markup=auto_copy_new_target_keyboard())
        return
    await state.update_data(target=target)
    await state.set_state(AutoCopyStates.confirming_new_category)
    data = await state.get_data()
    await message.answer(_add_confirm_text(data), reply_markup=auto_copy_add_confirm_keyboard(),
                         parse_mode="HTML")


def _add_confirm_text(data: dict) -> str:
    target = data.get("target")
    target_text = f"{target} копій" if target else "до ліміту FunPay"
    return (
        "<b>Додати категорію в чергу?</b>\n\n"
        f"Категорія: {escape(data.get('label', '—'))}\n"
        f"Кількість копій: {target_text}\n"
        "Критерії відбору: загальні для всіх категорій. Власні можна задати одразу "
        "(«Додати й налаштувати критерії») або пізніше в картці категорії."
    )


# --- buttons ----------------------------------------------------------------------------

@router.callback_query(F.data.startswith(AUTO_COPY_PREFIX))
async def auto_copy_callback_handler(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    if callback.message is None:
        return
    action, *args = callback.data[len(AUTO_COPY_PREFIX):].split(":")
    handler = ACTIONS.get(action)
    try:
        if handler is None:
            raise AutoCopyActionError("Ця кнопка застаріла. Відкрийте меню автокопіювання ще раз.")
        await handler(callback, state, *args)
    except AutoCopyActionError as exc:
        await _show(callback, f"⚠️ {escape(exc.message)}", auto_copy_back_keyboard())
    except (ValueError, TypeError):
        await _show(callback, "⚠️ Некоректна кнопка. Відкрийте меню ще раз.", auto_copy_back_keyboard())
    except Exception:
        logger.exception("Telegram auto-copy action %s failed", callback.data)
        await _show(callback, "⚠️ Не вдалося виконати дію. Спробуйте пізніше.", auto_copy_back_keyboard())


async def _menu(callback, state):
    await state.clear()
    await _show_menu(callback)


async def _home(callback, state):
    await state.clear()
    await callback.message.answer("Головне меню.", reply_markup=main_menu())


async def _ask_enable(callback, state):
    await _show(
        callback,
        "<b>Увімкнути автокопіювання?</b>\n\n"
        "Бот почне публікувати на FunPay реальні лоти — копії лотів конкурентів у категоріях "
        "черги, з паузами й денним лімітом.",
        auto_copy_enable_confirm_keyboard(),
    )


async def _enable(callback, state):
    await _show_menu(callback, "✅ Автокопіювання увімкнено.", await service.set_enabled(True))


async def _disable(callback, state):
    await _show_menu(callback, "⏸ Автокопіювання вимкнено.", await service.set_enabled(False))


async def _list(callback, state):
    await state.clear()
    await _show_list(callback)


async def _category(callback, state, entry_id):
    await state.clear()
    await _show_category(callback, int(entry_id))


async def _toggle_category(callback, state, entry_id, enabled):
    entry_id, enabled = int(entry_id), enabled == "1"
    overview = await service.set_category_enabled(entry_id, enabled)
    note = "▶️ Категорію увімкнено." if enabled else "⏸ Категорію вимкнено."
    await _show_category(callback, entry_id, note, overview)


async def _move(callback, state, entry_id, direction):
    entry_id, direction = int(entry_id), int(direction)
    if direction not in (-1, 1):
        raise ValueError(direction)
    overview = await service.move_category(entry_id, direction)
    await _show_category(callback, entry_id, "⬆️ Переміщено вище." if direction < 0 else "⬇️ Переміщено нижче.",
                         overview)


async def _ask_delete(callback, state, entry_id):
    entry_id = int(entry_id)
    entry = service.find_category(await service.get_overview(), entry_id)
    if entry is None:
        raise AutoCopyActionError("Категорію не знайдено — можливо, її вже видалили.")
    await _show(
        callback,
        f"<b>Видалити «{escape(category_name(entry))}» з черги?</b>\n\n"
        "Уже опубліковані лоти залишаться на FunPay; категорія лише зникне з автокопіювання.",
        auto_copy_delete_confirm_keyboard(entry_id),
    )


async def _delete(callback, state, entry_id):
    overview = await service.delete_category(int(entry_id))
    await _show_list(callback, "🗑 Категорію видалено з черги.", overview)


async def _ask_target(callback, state, entry_id):
    entry_id = int(entry_id)
    entry = service.find_category(await service.get_overview(), entry_id)
    if entry is None:
        raise AutoCopyActionError("Категорію не знайдено — можливо, її вже видалили.")
    await state.set_state(AutoCopyStates.waiting_for_target)
    await state.update_data(entry_id=entry_id)
    await _show(
        callback,
        f"<b>🎯 {escape(category_name(entry))}</b>\n\n"
        f"Зараз: {target_label(entry)}.\n\n{TARGET_HINT}",
        auto_copy_target_keyboard(entry_id),
    )


async def _target_unlimited(callback, state, entry_id):
    entry_id = int(entry_id)
    await state.clear()
    overview = await service.set_target(entry_id, None)
    await _show_category(callback, entry_id, "🎯 Ціль: до ліміту FunPay.", overview)


async def _preview(callback, state, entry_id, page="0"):
    entry_id, page = int(entry_id), max(0, int(page))
    overview = await service.get_overview()
    entry = service.find_category(overview, entry_id)
    if entry is None:
        raise AutoCopyActionError("Категорію не знайдено — можливо, її вже видалили.")
    end = (page + 1) * PREVIEW_PAGE_SIZE
    if end > PREVIEW_MAX:
        raise ValueError(page)
    await _show(callback, f"⏳ Завантажую лоти з FunPay для «{escape(category_name(entry))}»…", None)
    preview, currency = await service.get_preview(entry_id, min(PREVIEW_MAX, end + 1))
    await _show(callback, preview_text(entry, preview, currency, page),
                auto_copy_preview_keyboard(entry_id, page, len(preview.items) > end))


async def _start_add(callback, state):
    await state.clear()
    await state.set_state(AutoCopyStates.waiting_for_game_query)
    await _show(
        callback,
        "<b>➕ Нова категорія</b>\n\nНадішліть назву гри так, як вона називається на FunPay "
        "(наприклад, <i>Genshin</i>).",
        auto_copy_cancel_add_keyboard(),
    )


async def _choose_game(callback, state, game_id):
    options = await service.lots_subcategories(int(game_id))
    if not options:
        await _show(callback, "У цій грі немає категорій лотів, які можна копіювати. Оберіть іншу гру.",
                    auto_copy_subcategories_keyboard([]))
        return
    await _show(
        callback,
        f"<b>{escape(options[0].game)}</b>\n\nОберіть категорію лотів (✅ — уже в черзі):",
        auto_copy_subcategories_keyboard(options),
    )


async def _choose_subcategory(callback, state, category_id):
    option = await service.subcategory_option(int(category_id))
    if option is None:
        raise AutoCopyActionError("Автокопіювання доступне лише для категорій лотів.")
    label = f"{option.game} → {option.name}"
    if option.queued:
        await _show(callback, f"«{escape(label)}» уже є в черзі. Оберіть іншу категорію.",
                    auto_copy_cancel_add_keyboard())
        return
    await state.set_state(AutoCopyStates.waiting_for_new_target)
    await state.set_data({"category_id": option.id, "label": label})
    await _show(callback, f"<b>{escape(label)}</b>\n\nСкільки копій опублікувати?\n{TARGET_HINT}",
                auto_copy_new_target_keyboard())


async def _new_target_unlimited(callback, state, _value="none"):
    data = await state.get_data()
    if await state.get_state() != AutoCopyStates.waiting_for_new_target.state or "category_id" not in data:
        raise AutoCopyActionError("Додавання категорії застаріло. Почніть ще раз.")
    await state.update_data(target=None)
    await state.set_state(AutoCopyStates.confirming_new_category)
    await _show(callback, _add_confirm_text(await state.get_data()), auto_copy_add_confirm_keyboard())


async def _confirm_add(callback, state):
    data = await state.get_data()
    if await state.get_state() != AutoCopyStates.confirming_new_category.state or "category_id" not in data:
        raise AutoCopyActionError("Додавання категорії застаріло. Почніть ще раз.")
    await state.clear()
    overview = await service.add_category(data["category_id"], data.get("target"))
    await _show_list(callback, f"✅ «{escape(data.get('label', ''))}» додано в чергу.", overview)


ACTIONS = {
    "menu": _menu,
    "home": _home,
    "on": _ask_enable,
    "on!": _enable,
    "off": _disable,
    "list": _list,
    "c": _category,
    "en": _toggle_category,
    "mv": _move,
    "del": _ask_delete,
    "delok": _delete,
    "tg": _ask_target,
    "tgn": _target_unlimited,
    "pv": _preview,
    "add": _start_add,
    "g": _choose_game,
    "s": _choose_subcategory,
    "at": _new_target_unlimited,
    "ok": _confirm_add,
}


# --- criteria, order and restart ---------------------------------------------------------

NUMBER_HINTS = {
    "r": "Надішліть ціле число від 0 до 5 (зірки рейтингу продавця; без відгуків = 0).",
    "v": "Надішліть ціле число відгуків, 0 або більше.",
    "p": "Надішліть ціну, наприклад 10 або 2.50 (ціна для покупця, у валюті акаунта).",
}
MAX_REVIEWS = 10_000_000
MAX_PRICE = Decimal("1000000000")


def parse_criteria_value(code: str, text: str | None):
    """The typed value for a criteria field, or None if it is not valid."""
    value = (text or "").strip().replace(",", ".").replace(" ", "")
    if code.startswith("p"):
        try:
            number = Decimal(value)
        except InvalidOperation:
            return None
        if not number.is_finite() or number < 0 or number > MAX_PRICE or -number.as_tuple().exponent > 2:
            return None
        return str(number)
    if not value.isdigit():
        return None
    number = int(value)
    limit = 5 if code.startswith("r") else MAX_REVIEWS
    return number if number <= limit else None


def _entry_or_error(overview, entry_id: int):
    entry = service.find_category(overview, entry_id)
    if entry is None:
        raise AutoCopyActionError("Категорію не знайдено — можливо, її вже видалили.")
    return entry


def _criteria_target(overview, entry_id: int):
    """A queued category, or (id 0) the common criteria of all categories."""
    if entry_id != service.COMMON:
        return _entry_or_error(overview, entry_id)
    common = overview.common
    return SimpleNamespace(id=service.COMMON, filters=common.filters, sort_by=common.sort_by,
                           criteria=common.criteria, following=common.following,
                           own_filters=True, own_sort=True)


def _target_name(target) -> str:
    return "загальні критерії" if target.id == service.COMMON else category_name(target)


def criteria_text(entry, currency: str | None, note: str | None = None) -> str:
    lines = [note, ""] if note else []
    if entry.id == service.COMMON:
        lines += [
            "<b>🎛 Загальні критерії (для всіх категорій)</b>",
            "",
            f"Зараз: {escape(entry.criteria)}",
            f"Діють для категорій без власних критеріїв: {entry.following}. "
            "Зміна тут одразу діє на всі ці категорії.",
        ]
    else:
        lines += [
            f"<b>🎛 Критерії: {escape(category_name(entry))}</b>",
            "",
            f"Зараз: {escape(entry.criteria)}",
        ]
        if not entry.own_filters:
            lines.append("🌐 Діють загальні критерії. Якщо змінити щось тут, категорія отримає "
                         "власні (загальні + ваша зміна) і більше не залежатиме від загальних.")
        else:
            lines.append("✏️ У категорії власні критерії.")
        if not entry.own_sort:
            lines.append("Порядок вибору — загальний.")
    if currency:
        lines.append(f"Ціни — у валюті акаунта ({escape(currency)}), як їх бачить покупець.")
    lines += [
        "",
        "Натисніть параметр, щоб змінити його. Нові критерії діють на наступні копії; "
        "уже опубліковані лоти не змінюються.",
    ]
    return "\n".join(lines)


async def _show_criteria(callback, entry_id: int, note: str | None = None, overview=None) -> None:
    overview = overview or await service.get_overview()
    entry = _criteria_target(overview, entry_id)
    await _show(callback, criteria_text(entry, overview.currency, note), auto_copy_criteria_keyboard(entry))


async def _criteria(callback, state, entry_id):
    await state.clear()
    await _show_criteria(callback, int(entry_id))


async def _ask_number(callback, state, entry_id, code):
    entry_id = int(entry_id)
    if code not in CRITERIA_NUMBER_FIELDS:
        raise ValueError(code)
    entry = _criteria_target(await service.get_overview(), entry_id)
    field, label = CRITERIA_NUMBER_FIELDS[code]
    await state.set_state(AutoCopyStates.waiting_for_criteria_value)
    await state.set_data({"entry_id": entry_id, "code": code})
    current = criteria_value_text(code, getattr(entry.filters, field))
    await _show(
        callback,
        f"<b>{label}</b> — {escape(_target_name(entry))}\n\nЗараз: {escape(current)}\n\n"
        f"{NUMBER_HINTS[code[0]]}\nАбо натисніть «Без обмеження».",
        auto_copy_criteria_value_keyboard(entry_id, code),
    )


@router.message(AutoCopyStates.waiting_for_criteria_value, _is_input)
async def criteria_value_handler(message: Message, state: FSMContext):
    data = await state.get_data()
    entry_id, code = data.get("entry_id"), data.get("code")
    if code not in CRITERIA_NUMBER_FIELDS:
        await state.clear()
        await message.answer("Зміна критерію застаріла. Відкрийте критерії ще раз.")
        return
    value = parse_criteria_value(code, message.text)
    if value is None:
        await message.answer("Некоректне значення. " + NUMBER_HINTS[code[0]],
                             reply_markup=auto_copy_criteria_value_keyboard(entry_id, code))
        return
    field, label = CRITERIA_NUMBER_FIELDS[code]
    try:
        overview = await service.update_filters(entry_id, {field: value})
    except AutoCopyActionError as exc:
        # E.g. "from" above "to": keep waiting for a better number.
        await message.answer(f"⚠️ {exc.message}",
                             reply_markup=auto_copy_criteria_value_keyboard(entry_id, code))
        return
    await state.clear()
    entry = _criteria_target(overview, entry_id)
    await message.answer(
        criteria_text(entry, overview.currency, f"✅ {label}: {criteria_value_text(code, value)}"),
        reply_markup=auto_copy_criteria_keyboard(entry), parse_mode="HTML",
    )


async def _clear_number(callback, state, entry_id, code):
    entry_id = int(entry_id)
    if code not in CRITERIA_NUMBER_FIELDS:
        raise ValueError(code)
    field, label = CRITERIA_NUMBER_FIELDS[code]
    await state.clear()
    overview = await service.update_filters(entry_id, {field: None})
    await _show_criteria(callback, entry_id, f"✅ {label}: без обмеження", overview)


async def _toggle_flag(callback, state, entry_id, code):
    entry_id = int(entry_id)
    if code not in CRITERIA_FLAGS:
        raise ValueError(code)
    field, label = CRITERIA_FLAGS[code]
    entry = _criteria_target(await service.get_overview(), entry_id)
    value = not getattr(entry.filters, field)
    overview = await service.update_filters(entry_id, {field: value})
    await _show_criteria(callback, entry_id, f"{'✅' if value else '⬜'} {label}: {'так' if value else 'ні'}",
                         overview)


def _blocklist_items(text: str | None) -> list[str]:
    return [part.strip() for part in re.split(r"[\n,;]+", text or "") if part.strip()]


async def _ask_blocklist(callback, state, entry_id):
    entry_id = int(entry_id)
    entry = _criteria_target(await service.get_overview(), entry_id)
    items = _blocklist_items(entry.filters.seller_blocklist)
    await state.set_state(AutoCopyStates.waiting_for_blocklist)
    await state.set_data({"entry_id": entry_id})
    shown = ", ".join(items[:30]) + (f" … і ще {len(items) - 30}" if len(items) > 30 else "")
    await _show(
        callback,
        f"<b>🚫 Чорний список</b> — {escape(_target_name(entry))}\n\n"
        f"Зараз: {escape(shown) if items else 'порожній'}\n\n"
        "Надішліть ніки, ID або посилання на профілі продавців через кому чи з нового рядка — "
        "їх буде <b>додано</b> до списку. Лоти цих продавців не копіюватимуться.",
        auto_copy_blocklist_keyboard(entry_id, bool(items)),
    )


@router.message(AutoCopyStates.waiting_for_blocklist, _is_input)
async def blocklist_handler(message: Message, state: FSMContext):
    entry_id = (await state.get_data()).get("entry_id")
    added = _blocklist_items(message.text)
    if not added:
        await message.answer("Надішліть хоча б один нік, ID або посилання на профіль.")
        return
    try:
        overview = await service.get_overview()
        entry = _criteria_target(overview, entry_id)
        current = _blocklist_items(entry.filters.seller_blocklist)
        known = {item.casefold() for item in current}
        merged = current + [item for item in dict.fromkeys(added) if item.casefold() not in known]
        overview = await service.update_filters(entry_id, {"seller_blocklist": "\n".join(merged)})
    except AutoCopyActionError as exc:
        await message.answer(f"⚠️ {exc.message}")
        return
    await state.clear()
    entry = _criteria_target(overview, entry_id)
    await message.answer(
        criteria_text(entry, overview.currency, f"🚫 Чорний список: {len(merged)} записів."),
        reply_markup=auto_copy_criteria_keyboard(entry), parse_mode="HTML",
    )


async def _clear_blocklist(callback, state, entry_id):
    entry_id = int(entry_id)
    await state.clear()
    overview = await service.update_filters(entry_id, {"seller_blocklist": ""})
    await _show_criteria(callback, entry_id, "🚫 Чорний список очищено.", overview)


async def _sort_screen(callback, state, entry_id):
    entry_id = int(entry_id)
    overview = await service.get_overview()
    entry = _criteria_target(overview, entry_id)
    per_seller = overview.max_offers_per_seller
    lines = [
        f"<b>↕️ Порядок вибору лотів</b> — {escape(_target_name(entry))}",
        "",
        "Найсильніші продавці — рейтинг × кількість відгуків, онлайн, автовидача.",
        "Найдешевші — за зростанням ціни.",
        "Найбільше відгуків — продавці з найбільшою кількістю відгуків.",
        "",
        f"Від одного продавця — не більше {per_seller} лотів (змінюється у вебпанелі)."
        if per_seller else "Від одного продавця — без обмеження (змінюється у вебпанелі).",
    ]
    await _show(callback, "\n".join(lines), auto_copy_sort_keyboard(entry_id, entry.sort_by))


async def _set_sort(callback, state, entry_id, key):
    entry_id = int(entry_id)
    if key not in SORT_OPTIONS:
        raise ValueError(key)
    overview = await service.set_sort(entry_id, key)
    await _show_criteria(callback, entry_id, f"↕️ Порядок: {SORT_OPTIONS[key]}", overview)


async def _ask_reset_criteria(callback, state, entry_id):
    entry_id = int(entry_id)
    entry = _criteria_target(await service.get_overview(), entry_id)
    if entry_id == service.COMMON:
        question = ("<b>Замінити загальні критерії на фільтр сторінки «Ринок»?</b>\n\n"
                    "Зміна одразу подіє на всі категорії без власних критеріїв.")
        yes = "↩️ Так, замінити"
    else:
        question = (f"<b>Перейти на загальні критерії в «{escape(category_name(entry))}»?</b>\n\n"
                    "Власні критерії й порядок цієї категорії буде видалено; далі вона братиме загальні.")
        yes = "🌐 Так, перейти"
    await _show(callback, question, auto_copy_confirm_keyboard(yes, f"cm!:{entry_id}", f"cr:{entry_id}"))


async def _reset_criteria(callback, state, entry_id):
    entry_id = int(entry_id)
    overview = await service.reset_filters(entry_id)
    note = ("↩️ Загальні критерії взято з фільтра «Ринку»." if entry_id == service.COMMON
            else "🌐 Категорія тепер бере загальні критерії.")
    await _show_criteria(callback, entry_id, note, overview)


async def _ask_restart(callback, state, entry_id):
    entry_id = int(entry_id)
    entry = _entry_or_error(await service.get_overview(), entry_id)
    if entry.status not in ("active", "done"):
        question = (f"<b>Продовжити копіювання в «{escape(category_name(entry))}»?</b>\n\n"
                    f"Статус «{status_label(entry)}» буде знято, а {entry.skipped_count} пропущених лотів "
                    "повернуться в чергу — бот спробує їх знову.")
    else:
        question = (f"<b>Повернути {entry.skipped_count} пропущених лотів у чергу?</b>\n\n"
                    "Бот знову спробує їх скопіювати.")
    await _show(callback, question,
                auto_copy_confirm_keyboard("🔁 Так, продовжити", f"rs!:{entry_id}", f"c:{entry_id}"))


async def _restart(callback, state, entry_id):
    entry_id = int(entry_id)
    overview = await service.restart_category(entry_id)
    await _show_category(callback, entry_id, "🔁 Категорію відновлено: копіювання продовжиться.", overview)


async def _confirm_add_and_configure(callback, state):
    data = await state.get_data()
    if await state.get_state() != AutoCopyStates.confirming_new_category.state or "category_id" not in data:
        raise AutoCopyActionError("Додавання категорії застаріло. Почніть ще раз.")
    await state.clear()
    overview = await service.add_category(data["category_id"], data.get("target"))
    entry = next(item for item in overview.categories if item.category.id == data["category_id"])
    await _show_criteria(callback, entry.id, f"✅ «{escape(data.get('label', ''))}» додано в чергу. "
                                             "Налаштуйте критерії:", overview)


ACTIONS.update({
    "cr": _criteria,
    "cn": _ask_number,
    "cx": _clear_number,
    "ct": _toggle_flag,
    "cb": _ask_blocklist,
    "cbx": _clear_blocklist,
    "so": _sort_screen,
    "sos": _set_sort,
    "cm": _ask_reset_criteria,
    "cm!": _reset_criteria,
    "rs": _ask_restart,
    "rs!": _restart,
    "okc": _confirm_add_and_configure,
})


# --- copy price (multiplier) --------------------------------------------------------------

def multiplier_text(overview, note: str | None = None) -> str:
    current = float(overview.price_multiplier)
    currency = overview.currency or ""
    example = f"{100 * current:.2f} {currency}".strip()
    lines = [note, ""] if note else []
    lines += [
        "<b>💰 Ціна копій</b>",
        "",
        "Ціна в полі «за штуку» = ціна, яку видно в оригіналі, × множник. Комісію до неї додає сам FunPay.",
        "Діє на будь-яке копіювання: автокопіювання, кнопку на «Ринку» і автозаміну. "
        "Уже опубліковані лоти не змінюються.",
        "",
        f"Зараз: <b>×{current:g}</b>" + (" (як у конкурента)" if current == 1 else ""),
        f"Приклад: в оригіналі 100.00 {escape(currency)} → у поле «за штуку» піде {escape(example)}".rstrip(),
    ]
    return "\n".join(lines)


def parse_multiplier(text: str | None) -> Decimal | None:
    """0.5..5 with at most 3 decimals ("1.2", "1,25", "x1.2", "×1.2"), or None."""
    value = (text or "").strip().lower().lstrip("x×*").replace(",", ".").strip()
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    if not number.is_finite() or -number.as_tuple().exponent > 3:
        return None
    return number if Decimal("0.5") <= number <= Decimal("5") else None


async def _multiplier_screen(callback, state, note=None, overview=None):
    await state.clear()
    overview = overview or await service.get_overview()
    await _show(callback, multiplier_text(overview, note),
                auto_copy_multiplier_keyboard(float(overview.price_multiplier)))


async def _multiplier(callback, state):
    await _multiplier_screen(callback, state)


async def _set_multiplier_preset(callback, state, value):
    if value not in MULTIPLIER_PRESETS:
        raise ValueError(value)
    overview = await service.set_price_multiplier(value)
    await _multiplier_screen(callback, state, f"✅ Множник: ×{float(value):g}", overview)


async def _ask_multiplier(callback, state):
    await state.set_state(AutoCopyStates.waiting_for_multiplier)
    await _show(callback, "Надішліть множник від 0.5 до 5, наприклад <b>1.25</b> (на 25% дорожче) "
                          "або <b>0.95</b> (на 5% дешевше).", auto_copy_multiplier_input_keyboard())


@router.message(AutoCopyStates.waiting_for_multiplier, _is_input)
async def multiplier_input_handler(message: Message, state: FSMContext):
    value = parse_multiplier(message.text)
    if value is None:
        await message.answer("Некоректний множник. Надішліть число від 0.5 до 5, наприклад 1.2.",
                             reply_markup=auto_copy_multiplier_input_keyboard())
        return
    try:
        overview = await service.set_price_multiplier(value)
    except AutoCopyActionError as exc:
        await message.answer(f"⚠️ {exc.message}")
        return
    await state.clear()
    await message.answer(multiplier_text(overview, f"✅ Множник: ×{float(value):g}"),
                         reply_markup=auto_copy_multiplier_keyboard(float(overview.price_multiplier)),
                         parse_mode="HTML")


# --- pause between offers and daily limit -------------------------------------------------------

PACING_HINTS = {
    "lo": "Надішліть мінімальну паузу між лотами в секундах (ціле число від 0 до 86400).",
    "hi": "Надішліть максимальну паузу між лотами в секундах (ціле число від 0 до 86400).",
    "day": "Надішліть, скільки лотів можна опублікувати за 24 години (0 — без ліміту, максимум 10000).",
}


def _seconds(value: float) -> str:
    value = int(round(value))
    return f"{value // 60} хв {value % 60} с" if value >= 60 else f"{value} с"


def pacing_text(overview, note: str | None = None) -> str:
    pacing = overview.pacing
    limit = f"{pacing.daily_limit}" if pacing.daily_limit > 0 else "без ліміту"
    wait = f"через {_seconds(pacing.wait_seconds)}" if pacing.wait_seconds > 0 else "можна зараз"
    lines = [note, ""] if note else []
    lines += [
        "<b>⏱ Пауза між лотами і денний ліміт</b>",
        "",
        "Діє на будь-яку публікацію: автокопіювання, кнопку на «Ринку» і чергу «Публікацій». "
        "Між двома лотами бот чекає випадковий час у діапазоні — захист від блокування FunPay.",
        "",
        f"Пауза: {_seconds(pacing.min_delay_seconds)} – {_seconds(pacing.max_delay_seconds)}",
        f"Ліміт за 24 год: {limit}",
        f"Опубліковано за 24 год: {pacing.published_last_24h}",
        f"Наступна публікація: {wait}",
        "Значення: " + ("свої (змінені тут або у вебпанелі)" if pacing.custom else "типові з .env"),
    ]
    return "\n".join(lines)


def parse_pacing_value(code: str, text: str | None) -> int | None:
    value = (text or "").strip()
    if not value.isdigit():
        return None
    number = int(value)
    limit = 10000 if code == "day" else 86400
    return number if number <= limit else None


async def _pacing_screen(callback, state, note=None, overview=None):
    await state.clear()
    overview = overview or await service.get_overview()
    await _show(callback, pacing_text(overview, note), auto_copy_pacing_keyboard(overview.pacing))


async def _pacing(callback, state):
    await _pacing_screen(callback, state)


async def _ask_pacing_value(callback, state, code):
    if code not in PACING_FIELD_CODES:
        raise ValueError(code)
    await state.set_state(AutoCopyStates.waiting_for_pacing_value)
    await state.set_data({"code": code})
    await _show(callback, f"<b>{PACING_FIELD_CODES[code][1]}</b>\n\n{PACING_HINTS[code]}",
                auto_copy_pacing_input_keyboard())


@router.message(AutoCopyStates.waiting_for_pacing_value, _is_input)
async def pacing_value_handler(message: Message, state: FSMContext):
    code = (await state.get_data()).get("code")
    if code not in PACING_FIELD_CODES:
        await state.clear()
        await message.answer("Зміна паузи застаріла. Відкрийте «⏱ Пауза і ліміт» ще раз.")
        return
    value = parse_pacing_value(code, message.text)
    if value is None:
        await message.answer("Некоректне значення. " + PACING_HINTS[code],
                             reply_markup=auto_copy_pacing_input_keyboard())
        return
    field, label = PACING_FIELD_CODES[code]
    try:
        overview = await service.set_pacing_value(field, value)
    except AutoCopyActionError as exc:
        # E.g. "pause from" above "pause to": keep waiting for another number.
        await message.answer(f"⚠️ {exc.message}", reply_markup=auto_copy_pacing_input_keyboard())
        return
    await state.clear()
    await message.answer(pacing_text(overview, f"✅ {label}: {value}"),
                         reply_markup=auto_copy_pacing_keyboard(overview.pacing), parse_mode="HTML")


async def _ask_reset_pacing(callback, state):
    await _show(
        callback,
        "<b>Повернути типові паузу й ліміт з .env?</b>\n\nВаші значення буде скинуто.",
        auto_copy_confirm_keyboard("↩️ Так, повернути", "pcr!", "pc"),
    )


async def _reset_pacing(callback, state):
    overview = await service.reset_pacing()
    await _pacing_screen(callback, state, "↩️ Повернуто типові значення з .env.", overview)


ACTIONS.update({
    "pm": _multiplier,
    "pms": _set_multiplier_preset,
    "pmi": _ask_multiplier,
    "pc": _pacing,
    "pcv": _ask_pacing_value,
    "pcr": _ask_reset_pacing,
    "pcr!": _reset_pacing,
})
