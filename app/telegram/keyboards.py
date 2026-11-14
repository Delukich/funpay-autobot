from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔎 Знайти оригінал")],
            [KeyboardButton(text="⚙️ Автокопіювання")],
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
