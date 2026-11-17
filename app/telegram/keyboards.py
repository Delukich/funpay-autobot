from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


# Not translated: it must be recognisable in any language.
LANGUAGE_BUTTON = "🌐 Language"


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔎 Знайти оригінал")],
            [KeyboardButton(text="⚙️ Автокопіювання")],
            [KeyboardButton(text=LANGUAGE_BUTTON)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Оберіть функцію",
    )


def original_matches_keyboard(matches) -> InlineKeyboardMarkup:
    buttons = []

    for index, match in enumerate(matches, start=1):
        buttons.append([
            InlineKeyboardButton(
                text=f"{index}. Переглянути оригінал",
                callback_data=f"orig:{match.draft.id}",
            )
        ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


# --- auto-copy ----------------------------------------------------------------
# Every auto-copy callback starts with "ac:" so it never collides with "orig:".
# Telegram limits callback_data to 64 bytes; ids here are small integers.
AUTO_COPY_PREFIX = "ac:"
MAIN_MENU_TEXT = "⬅️ Головне меню"


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=AUTO_COPY_PREFIX + data)


def _short(text: str, limit: int = 40) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def auto_copy_menu_keyboard(enabled: bool) -> InlineKeyboardMarkup:
    toggle = _button("⏸ Вимкнути", "off") if enabled else _button("▶️ Увімкнути", "on")
    return InlineKeyboardMarkup(inline_keyboard=[
        [toggle],
        [_button("📋 Категорії", "list")],
        [_button("🎛 Загальні критерії", "cr:0")],
        [_button("💰 Ціна копій", "pm"), _button("⏱ Пауза і ліміт", "pc")],
        [_button("🔄 Оновити", "menu")],
        [_button(MAIN_MENU_TEXT, "home")],
    ])


def auto_copy_enable_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("✅ Так, увімкнути", "on!")],
        [_button("Скасувати", "menu")],
    ])


def auto_copy_categories_keyboard(categories) -> InlineKeyboardMarkup:
    # One full-width button per category; removing it is in the category card.
    rows = [
        [_button(_short(f"{index}. {item.category.game.name} → {item.category.name}", 60), f"c:{item.id}")]
        for index, item in enumerate(categories, start=1)
    ]
    rows.append([_button("➕ Додати категорію", "add")])
    rows.append([_button("⬅️ Назад", "menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_category_keyboard(entry, is_first: bool, is_last: bool) -> InlineKeyboardMarkup:
    toggle = (
        _button("⏸ Вимкнути категорію", f"en:{entry.id}:0")
        if entry.enabled else _button("▶️ Увімкнути категорію", f"en:{entry.id}:1")
    )
    move = []
    if not is_first:
        move.append(_button("⬆️ Вище", f"mv:{entry.id}:-1"))
    if not is_last:
        move.append(_button("⬇️ Нижче", f"mv:{entry.id}:1"))
    rows = [[toggle]]
    if move:
        rows.append(move)
    rows += [
        [_button("🎯 Кількість копій", f"tg:{entry.id}")],
        [_button("🎛 Критерії і порядок", f"cr:{entry.id}")],
        [_button("👀 Що буде скопійовано", f"pv:{entry.id}:0")],
        [_button("🗑 Видалити з черги", f"del:{entry.id}")],
        [_button("⬅️ До списку", "list")],
    ]
    # Same rule as the web panel: "done" is reopened by a higher target.
    if entry.status not in ("active", "done"):
        rows.insert(-2, [_button("🔁 Продовжити копіювання", f"rs:{entry.id}")])
    elif entry.skipped_count:
        rows.insert(-2, [_button(f"↩️ Скинути пропущені ({entry.skipped_count})", f"rs:{entry.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_delete_confirm_keyboard(entry_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("🗑 Так, видалити", f"delok:{entry_id}")],
        [_button("Скасувати", f"c:{entry_id}")],
    ])


def auto_copy_target_keyboard(entry_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("♾ До ліміту FunPay", f"tgn:{entry_id}")],
        [_button("Скасувати", f"c:{entry_id}")],
    ])


def auto_copy_preview_keyboard(entry_id: int, page: int, has_next: bool) -> InlineKeyboardMarkup:
    paging = []
    if page > 0:
        paging.append(_button("◀️ Попередні", f"pv:{entry_id}:{page - 1}"))
    if has_next:
        paging.append(_button("Наступні ▶️", f"pv:{entry_id}:{page + 1}"))
    rows = [paging] if paging else []
    rows.append([_button("⬅️ До категорії", f"c:{entry_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_cancel_add_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_button("Скасувати", "list")]])


def auto_copy_games_keyboard(games) -> InlineKeyboardMarkup:
    rows = [[_button(_short(game.name), f"g:{game.id}")] for game in games]
    rows.append([_button("Скасувати", "list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_subcategories_keyboard(options) -> InlineKeyboardMarkup:
    rows = [
        [_button(_short(("✅ " if option.queued else "") + option.name), f"s:{option.id}")]
        for option in options
    ]
    rows.append([_button("🔎 Інша гра", "add")])
    rows.append([_button("Скасувати", "list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_new_target_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("♾ До ліміту FunPay", "at:none")],
        [_button("Скасувати", "list")],
    ])


def auto_copy_add_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("✅ Додати", "ok")],
        [_button("🎛 Додати й налаштувати критерії", "okc")],
        [_button("Скасувати", "list")],
    ])


def auto_copy_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_button("⬅️ До меню автокопіювання", "menu")]])


# --- criteria of one category -------------------------------------------------------
# Short field codes keep callback_data far below Telegram's 64 bytes.
CRITERIA_NUMBER_FIELDS = {
    "rmin": ("min_rating", "Рейтинг від"),
    "rmax": ("max_rating", "Рейтинг до"),
    "vmin": ("min_reviews", "Відгуків від"),
    "vmax": ("max_reviews", "Відгуків до"),
    "pmin": ("min_price", "Ціна від"),
    "pmax": ("max_price", "Ціна до"),
}
CRITERIA_FLAGS = {
    "on": ("online_only", "Лише продавці онлайн"),
    "ad": ("auto_delivery_only", "Лише з автовидачею"),
    "rent": ("skip_rentals", "Без оренди"),
}
SORT_OPTIONS = {
    "strongest": "Найсильніші продавці",
    "cheapest": "Найдешевші",
    "reviews": "Найбільше відгуків",
}


def criteria_value_text(code: str, value) -> str:
    if value is None or value == "":
        return "—"
    if code.startswith("r"):
        return f"{value}★"
    if code.startswith("p"):
        return f"{float(value):g}"
    return str(value)


def auto_copy_criteria_keyboard(entry) -> InlineKeyboardMarkup:
    filters = entry.filters.model_dump()

    def number(code):
        field, label = CRITERIA_NUMBER_FIELDS[code]
        return _button(f"{label}: {criteria_value_text(code, filters[field])}", f"cn:{entry.id}:{code}")

    rows = [[number("rmin"), number("rmax")], [number("vmin"), number("vmax")], [number("pmin"), number("pmax")]]
    for code, (field, label) in CRITERIA_FLAGS.items():
        rows.append([_button(("✅ " if filters[field] else "⬜ ") + label, f"ct:{entry.id}:{code}")])
    blocked = sum(len(part) for part in entry.filters.to_filter().blocked)
    rows.append([_button(f"🚫 Чорний список ({blocked})", f"cb:{entry.id}")])
    rows.append([_button(f"↕️ Порядок: {SORT_OPTIONS.get(entry.sort_by, entry.sort_by)}", f"so:{entry.id}")])
    if entry.id == 0:  # the common criteria
        rows.append([_button("↩️ Як фільтр «Ринку»", "cm:0")])
        rows.append([_button("⬅️ До меню автокопіювання", "menu")])
        return InlineKeyboardMarkup(inline_keyboard=rows)
    if entry.own_filters or entry.own_sort:
        rows.append([_button("🌐 Використовувати загальні", f"cm:{entry.id}")])
    rows.append([_button("👀 Що буде скопійовано", f"pv:{entry.id}:0")])
    rows.append([_button("⬅️ До категорії", f"c:{entry.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_criteria_value_keyboard(entry_id: int, code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("✖ Без обмеження", f"cx:{entry_id}:{code}")],
        [_button("Скасувати", f"cr:{entry_id}")],
    ])


def auto_copy_blocklist_keyboard(entry_id: int, has_items: bool) -> InlineKeyboardMarkup:
    rows = [[_button("🗑 Очистити список", f"cbx:{entry_id}")]] if has_items else []
    rows.append([_button("Скасувати", f"cr:{entry_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_sort_keyboard(entry_id: int, current: str) -> InlineKeyboardMarkup:
    rows = [
        [_button(("● " if key == current else "○ ") + label, f"sos:{entry_id}:{key}")]
        for key, label in SORT_OPTIONS.items()
    ]
    rows.append([_button("⬅️ До критеріїв", f"cr:{entry_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_confirm_keyboard(yes_text: str, yes_data: str, no_data: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button(yes_text, yes_data)],
        [_button("Скасувати", no_data)],
    ])


# --- copy price and pacing --------------------------------------------------------------
MULTIPLIER_PRESETS = ("1", "1.1", "1.2", "1.3", "1.5")
PACING_FIELD_CODES = {
    "lo": ("min_delay_seconds", "Пауза від"),
    "hi": ("max_delay_seconds", "Пауза до"),
    "day": ("daily_limit", "Ліміт за 24 год"),
}


def auto_copy_multiplier_keyboard(current: float) -> InlineKeyboardMarkup:
    presets = [
        _button(("● " if float(value) == current else "") + f"×{value}", f"pms:{value}")
        for value in MULTIPLIER_PRESETS
    ]
    return InlineKeyboardMarkup(inline_keyboard=[
        presets[:3],
        presets[3:],
        [_button("✏️ Інше значення", "pmi")],
        [_button("⬅️ До меню автокопіювання", "menu")],
    ])


def auto_copy_multiplier_input_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_button("Скасувати", "pm")]])


def auto_copy_pacing_keyboard(pacing) -> InlineKeyboardMarkup:
    limit = str(pacing.daily_limit) if pacing.daily_limit > 0 else "без ліміту"
    rows = [
        [
            _button(f"Пауза від: {pacing.min_delay_seconds:g} с", "pcv:lo"),
            _button(f"Пауза до: {pacing.max_delay_seconds:g} с", "pcv:hi"),
        ],
        [_button(f"Ліміт за 24 год: {limit}", "pcv:day")],
    ]
    if pacing.custom:
        rows.append([_button("↩️ Типові значення (.env)", "pcr")])
    rows.append([_button("⬅️ До меню автокопіювання", "menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def auto_copy_pacing_input_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_button("Скасувати", "pc")]])
