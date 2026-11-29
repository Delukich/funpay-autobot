"""Interface translations: engine, catalog coverage, language switch, pages and bot."""

import asyncio
import glob
import json
import re
from types import SimpleNamespace

import pytest
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from app.core import i18n
from app.core.i18n import Catalog, language_from_header, normalize_language, translate
from app.i18n.extract import (
    collect,
    extract_js,
    extract_python,
    extract_template_calls,
)
from app.telegram import translation
from app.telegram.translation import translate_method, variants

CYRILLIC = re.compile(r"[А-Яа-яІіЇїЄєҐґ]")


def catalog_messages(language="en"):
    messages = {}
    for path in sorted(glob.glob(f"app/i18n/{language}/*.json")):
        with open(path, encoding="utf-8") as handle:
            messages.update(json.load(handle))
    return messages


# ---------------------------------------------------------------------------- engine

def test_exact_and_pattern_messages():
    catalog = Catalog({
        "Зберегти": "Save",
        "Показано {0} із {1}": "Showing {0} of {1}",
        "Статус: {0}": "Status: {0}",
        "активна": "active",
    })
    assert catalog.translate("Зберегти") == "Save"
    assert catalog.translate("  Зберегти  ") == "  Save  "  # surrounding whitespace is kept
    assert catalog.translate("Показано 3 із 10") == "Showing 3 of 10"
    assert catalog.translate("Статус: активна") == "Status: active"  # arguments are translated too
    assert catalog.translate("Невідомо") == "Невідомо"  # untranslated text stays as it is
    assert catalog.translate("No Cyrillic here") == "No Cyrillic here"


def test_the_most_specific_pattern_wins():
    catalog = Catalog({"{0} від {1}": "{0} from {1}", "відгуків від {0}": "reviews from {0}"})
    assert catalog.translate("відгуків від 300") == "reviews from 300"


def test_lines_and_joined_parts_translate_one_by_one():
    catalog = Catalog({"Так": "Yes", "Ні": "No", "рейтинг від {0}★": "rating from {0}★"})
    assert catalog.translate("Так\nНі") == "Yes\nNo"
    assert catalog.translate("рейтинг від 4★ · Так") == "rating from 4★ · Yes"
    assert catalog.translate("Так, Ні") == "Yes, No"


def test_translate_fills_arguments_in_every_language():
    assert translate("Версія {0}", "uk", "1.0") == "Версія 1.0"
    assert translate("Показано {0} із {1} чернеток", "en", 1, 2) == "Showing 1 of 2 drafts"


def test_language_choice():
    assert normalize_language("en-GB") == "en"
    assert normalize_language("de") is None
    assert language_from_header("uk-UA,uk;q=0.9,en;q=0.8") == "uk"
    assert language_from_header("ru-RU,ru;q=0.9") == "uk"
    assert language_from_header("en-US,en;q=0.9") == "en"
    assert language_from_header("de-DE,de;q=0.9") == "en"
    assert language_from_header(None) == i18n.DEFAULT_LANGUAGE  # no header: the default


# ------------------------------------------------------------------ extractor itself

def test_extract_javascript_strings():
    source = '''
      const a = "Зберегти";            // "Коментар"
      /* "Блок" */
      const b = `Показано ${count} із ${total}`;
      const c = cond ? `Так ${x ? `вкладено ${y}` : "ні"}` : 'Інакше';
      const d = /опис|description/i.test(text);
      const e = "plain ascii";
    '''
    assert extract_js(source) == {
        "Зберегти", "Показано {0} із {1}", "Так {0}", "вкладено {0}", "ні", "Інакше",
    }


def test_extract_python_strings_skips_docstrings():
    source = '''
"""Модульний опис."""

def run(name):
    """Опис функції."""
    return f"Привіт {name}, {name.upper()}" + "Світ"
'''
    assert extract_python(source) == {"Привіт {0}, {1}", "Світ"}


def test_extract_template_calls():
    assert extract_template_calls('<p>{{ _("Зберегти") }} {{ _(\'Скасувати\', 1) }} {{ _("abc") }}</p>') == {
        "Зберегти", "Скасувати",
    }


# ------------------------------------------------------------------- catalog coverage

def test_every_ukrainian_text_has_an_english_translation():
    """New or changed texts must be translated (or listed in app/i18n/ignore.json)."""
    known = {key.strip() for key in catalog_messages()}
    with open("app/i18n/ignore.json", encoding="utf-8") as handle:
        known |= {text.strip() for text in json.load(handle)}
    missing = {}
    for area, files in collect().items():
        for path, messages in files.items():
            for message in messages:
                if message.strip() not in known:
                    missing.setdefault(path, []).append(message)
    assert not missing, "Add English translations to app/i18n/en/*.json:\n" + json.dumps(
        missing, ensure_ascii=False, indent=1)


def test_translations_keep_their_placeholders():
    for source, target in catalog_messages().items():
        assert sorted(re.findall(r"\{\d+\}", source)) == sorted(re.findall(r"\{\d+\}", target)), source


def test_translations_are_english():
    for source, target in catalog_messages().items():
        assert not CYRILLIC.search(target), (source, target)


# ----------------------------------------------------------------------------- pages

PAGES = ["/", "/originals", "/auto-copy", "/market", "/publications", "/drafts", "/products", "/settings", "/templates"]


def visible_text(html: str) -> str:
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


@pytest.mark.parametrize("path", PAGES)
def test_pages_are_fully_english(client, path):
    page = client.get(path, headers={"Accept-Language": "en-US,en;q=0.9"})
    assert page.status_code == 200
    assert '<html lang="en">' in page.text
    text = visible_text(page.text)
    assert not CYRILLIC.search(text), CYRILLIC.findall(text)[:10]
    attributes = re.findall(r'(?:placeholder|title|aria-label)="([^"]*)"', page.text)
    assert not [value for value in attributes if CYRILLIC.search(value) and value != "Українська"]


@pytest.mark.parametrize("path", PAGES)
def test_pages_stay_ukrainian_by_default(client, path):
    page = client.get(path)
    assert '<html lang="uk">' in page.text
    assert CYRILLIC.search(visible_text(page.text))


@pytest.mark.parametrize(
    ("accept_language", "expected_text", "cancel_label", "delete_label"),
    [
        (
            "en-US,en;q=0.9",
            "Remove the category from auto-copy? Published listings will stay.",
            "Cancel",
            "Delete",
        ),
        (
            "uk-UA,uk;q=0.9",
            "Прибрати категорію з автокопіювання? Опубліковані лоти залишаться.",
            "Скасувати",
            "Видалити",
        ),
    ],
)
def test_auto_copy_delete_dialog_is_localized(
    client, accept_language, expected_text, cancel_label, delete_label
):
    page = client.get("/auto-copy", headers={"Accept-Language": accept_language})
    assert page.status_code == 200
    dialog = page.text.split('<dialog id="delete-category-dialog"', 1)[1].split("</dialog>", 1)[0]
    dialog_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", dialog)).strip()
    assert expected_text in dialog_text
    assert cancel_label in dialog_text
    assert delete_label in dialog_text


def test_language_follows_the_browser_and_the_cookie(client):
    english = client.get("/", headers={"Accept-Language": "en"})
    assert 'data-language="en"' in english.text and "Overview" in english.text
    # An explicit choice beats the browser preference.
    client.cookies.set("lang", "uk")
    assert '<html lang="uk">' in client.get("/", headers={"Accept-Language": "en"}).text


def test_switching_the_language_sets_the_cookie(client, monkeypatch):
    saved = []
    from app.api import language as language_api

    monkeypatch.setattr(language_api, "save_language", lambda db, code: saved.append(code) or code)
    response = client.put("/api/language", json={"language": "en"})
    assert response.status_code == 200 and response.json() == {"language": "en"}
    assert "lang=en" in response.headers["set-cookie"] and saved == ["en"]
    assert client.put("/api/language", json={"language": "de"}).status_code == 422


def test_browser_script_carries_the_catalog(client):
    script = client.get("/i18n.js?lang=en")
    assert script.status_code == 200 and "javascript" in script.headers["content-type"]
    assert script.text.startswith("window.I18N = ") and '"Зберегти": "Save"' in script.text
    assert client.get("/i18n.js?lang=uk").text.startswith('window.I18N = {"lang": "uk", "messages": {}}')
    assert client.get("/i18n.js?lang=xx").text.startswith('window.I18N = {"lang": "uk"')


def test_api_errors_are_translated(client):
    ukrainian = client.get("/api/drafts/999")
    english = client.get("/api/drafts/999", headers={"Accept-Language": "en"})
    assert ukrainian.status_code == english.status_code == 404
    assert ukrainian.json()["detail"] == "Чернетку не знайдено."
    assert english.json()["detail"] == "Draft not found."


# ------------------------------------------------------------------------ Telegram bot

def test_bot_texts_and_buttons_are_translated():
    method = SendMessage(
        chat_id=1,
        text="<b>⚙️ Автокопіювання</b>\n\nКатегорій у черзі: 3",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="📋 Категорії", callback_data="ac:list"),
        ]]),
    )
    translated = translate_method(method, "en")
    assert translated.text == "<b>⚙️ Auto-copy</b>\n\nCategories in the queue: 3"
    button = translated.reply_markup.inline_keyboard[0][0]
    assert (button.text, button.callback_data) == ("📋 Categories", "ac:list")  # callbacks are untouched
    assert method.text.startswith("<b>⚙️ Автокопіювання")  # the original is not modified

    menu = SendMessage(chat_id=1, text="x", reply_markup=ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🔎 Знайти оригінал")]], input_field_placeholder="Оберіть функцію"))
    result = translate_method(menu, "en").reply_markup
    assert result.keyboard[0][0].text == "🔎 Find original"
    assert result.input_field_placeholder == "Choose a function"


def test_generated_auto_copy_price_screen_is_fully_english():
    from decimal import Decimal
    from types import SimpleNamespace

    from app.telegram.auto_copy_handlers import multiplier_text

    overview = SimpleNamespace(price_multiplier=Decimal("1"), currency="USD")
    translated = translate(multiplier_text(overview), "en")

    assert "Now: <b>×1</b> (same as the competitor)" in translated
    assert not CYRILLIC.search(translated)


def test_menu_buttons_are_recognised_in_every_language():
    assert variants("⚙️ Автокопіювання") == {"⚙️ Автокопіювання", "⚙️ Auto-copy"}


def test_middleware_translates_only_in_english(monkeypatch):
    sent = []

    async def make_request(bot, method):
        sent.append(method.text)

    method = SendMessage(chat_id=1, text="Головне меню.")
    for language, expected in (("uk", "Головне меню."), ("en", "Main menu.")):
        monkeypatch.setattr(translation, "background_language", lambda language=language: language)
        asyncio.run(translation.TranslationMiddleware()(make_request, None, method))
        assert sent[-1] == expected


def test_language_command_switches_and_confirms(monkeypatch):
    from app.telegram import handlers

    answers = []

    class FakeMessage:
        async def answer(self, text, **kwargs):
            answers.append(text)

    class FakeState:
        async def clear(self):
            pass

    monkeypatch.setattr(handlers, "switch_language", lambda: "en")
    asyncio.run(handlers.language_handler(FakeMessage(), FakeState()))
    monkeypatch.setattr(handlers, "switch_language", lambda: "uk")
    asyncio.run(handlers.language_handler(FakeMessage(), FakeState()))
    assert answers == ["✅ Language: English", "✅ Мова: українська"]


def test_notifications_follow_the_language(monkeypatch):
    from app.services import notifications

    sent = []
    monkeypatch.setattr(notifications.settings, "TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr(notifications.settings, "TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(notifications, "TelegramNotifier", lambda token, chat: SimpleNamespace(send=sent.append))
    for language in ("uk", "en"):
        monkeypatch.setattr(notifications, "background_language", lambda language=language: language)
        notifications.send_telegram("⚠️ Лот #5 зник із FunPay (завдання #7). Перевір його.")
    assert sent == [
        "⚠️ Лот #5 зник із FunPay (завдання #7). Перевір його.",
        "⚠️ Listing #5 disappeared from FunPay (task #7). Check it.",
    ]
