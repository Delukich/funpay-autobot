"""Telegram «⚙️ Автокопіювання»: menus, queue changes, add flow, preview, access.

The adapter runs against a throwaway SQLite database; FunPay is faked, so
nothing is published and auto-copy is never switched on for real.
"""

import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.api import auto_copy as api
from app.db.models import AppSettings, AutoCopyCategory, FunPayCategory
from app.services.market import CandidateOverview
from app.telegram import auto_copy as service
from app.telegram import auto_copy_handlers as handlers
from app.telegram import security
from app.telegram.security import AccessMiddleware
from app.telegram.states import AutoCopyStates
from tests.test_auto_copy import Client, offer


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.answers = []
        self.edits = []

    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))

    async def edit_text(self, text, **kwargs):
        self.edits.append((text, kwargs))

    @property
    def last(self):
        return (self.edits + self.answers)[-1] if (self.edits or self.answers) else None


class FakeCallback:
    def __init__(self, data, message=None, user_id=1):
        self.data = data
        self.message = message or FakeMessage()
        self.from_user = SimpleNamespace(id=user_id)
        self.answered = []

    async def answer(self, text=None, **kwargs):
        self.answered.append((text, kwargs))


def make_state():
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))


def run(coro):
    return asyncio.run(coro)


def callback_data(markup):
    return [button.callback_data for row in markup.inline_keyboard for button in row]


@pytest.fixture
def db(api_session_factory, catalog, monkeypatch):
    """The adapter on a test database with a second lots and one chips category."""
    monkeypatch.setattr(service, "SessionLocal", api_session_factory)
    with api_session_factory() as session:
        second = FunPayCategory(kind="lots", funpay_id=3487, name="Предмети", parent_id=catalog["game"])
        chips = FunPayCategory(kind="chips", funpay_id=99, name="Золото", parent_id=catalog["game"])
        session.add_all([second, chips])
        session.commit()
        ids = {**catalog, "second": second.id, "chips": chips.id}
    return SimpleNamespace(factory=api_session_factory, ids=ids)


def add(db, key="active", target=None):
    return run(service.add_category(db.ids[key], target))


def entries(db):
    with db.factory() as session:
        return [(e.category_id, e.position, e.enabled, e.target_count)
                for e in session.query(AutoCopyCategory).order_by(AutoCopyCategory.position)]


def press(data, state=None, message=None):
    callback = FakeCallback(data, message)
    run(handlers.auto_copy_callback_handler(callback, state or make_state()))
    return callback


# --- main menu and status ------------------------------------------------------------

def test_menu_shows_status_counts_and_buttons(db):
    add(db, "active", 3)
    add(db, "second")
    run(service.set_category_enabled(entries_ids(db)[1], False))

    message = FakeMessage("⚙️ Автокопіювання")
    state = make_state()
    run(state.set_state(AutoCopyStates.waiting_for_target))
    run(handlers.auto_copy_menu_handler(message, state))

    text, kwargs = message.answers[-1]
    assert "вимкнено" in text
    assert "Категорій у черзі: 2" in text
    assert "Увімкнених категорій: 1" in text
    assert callback_data(kwargs["reply_markup"]) == ["ac:on", "ac:list", "ac:cr:0", "ac:pm", "ac:pc", "ac:menu", "ac:home"]
    assert run(state.get_state()) is None  # the menu button resets any pending input


def entries_ids(db):
    with db.factory() as session:
        return [e.id for e in session.query(AutoCopyCategory).order_by(AutoCopyCategory.position)]


def test_status_is_read_through_the_api(db):
    overview = run(service.get_overview())
    assert overview.enabled is False and overview.categories == []
    with db.factory() as session:
        session.get(AppSettings, 1).auto_copy_enabled = True
        session.commit()
    assert run(service.get_overview()).enabled is True


def test_refresh_and_home_buttons(db):
    callback = press("ac:menu")
    assert "Автокопіювання" in callback.message.last[0]
    assert callback.answered  # the spinner is always closed

    home = press("ac:home")
    assert home.message.answers[-1][0] == "Головне меню."


def test_enabling_needs_confirmation_and_disabling_does_not(db, monkeypatch):
    calls = []

    async def fake_set_enabled(enabled):
        calls.append(enabled)
        return await service.get_overview()

    # The real setting is never switched on in tests.
    monkeypatch.setattr(service, "set_enabled", fake_set_enabled)

    ask = press("ac:on")
    assert calls == []
    assert callback_data(ask.message.last[1]["reply_markup"]) == ["ac:on!", "ac:menu"]

    press("ac:on!")
    press("ac:off")
    assert calls == [True, False]


def test_disable_really_turns_auto_copy_off(db):
    run(service.get_overview())  # creates the settings row
    with db.factory() as session:
        session.get(AppSettings, 1).auto_copy_enabled = True
        session.commit()
    press("ac:off")
    with db.factory() as session:
        assert session.get(AppSettings, 1).auto_copy_enabled is False


# --- categories list and card --------------------------------------------------------

def test_categories_list_in_queue_order_with_status_and_target(db):
    add(db, "active", 5)
    add(db, "second")
    first, second = entries_ids(db)
    run(service.set_category_enabled(second, False))

    callback = press("ac:list")
    text, kwargs = callback.message.last
    assert text.index("Аккаунты") < text.index("Предмети")
    assert "скопійовано 0 з 5" in text
    assert "до ліміту FunPay" in text
    assert "вимкнена" in text and "готова (автокопіювання вимкнене)" in text
    assert callback_data(kwargs["reply_markup"]) == [f"ac:c:{first}", f"ac:c:{second}", "ac:add", "ac:menu"]


def test_empty_queue_offers_adding(db):
    text, kwargs = press("ac:list").message.last
    assert "Черга порожня" in text
    assert "ac:add" in callback_data(kwargs["reply_markup"])


def test_category_card_has_info_and_controls(db):
    add(db, "active", 2)
    add(db, "second")
    first, second = entries_ids(db)

    text, kwargs = press(f"ac:c:{first}").message.last
    assert "Позиція в черзі: 1 з 2" in text
    assert "скопійовано 0 з 2" in text
    assert "Критерії:" in text
    buttons = callback_data(kwargs["reply_markup"])
    assert f"ac:mv:{first}:1" in buttons and f"ac:mv:{first}:-1" not in buttons  # already first
    assert {f"ac:en:{first}:0", f"ac:tg:{first}", f"ac:pv:{first}:0", f"ac:del:{first}", "ac:list"} <= set(buttons)


def test_enable_and_disable_category(db):
    add(db)
    (entry_id,) = entries_ids(db)

    text, _ = press(f"ac:en:{entry_id}:0").message.last
    assert "вимкнено" in text and entries(db)[0][2] is False
    press(f"ac:en:{entry_id}:1")
    assert entries(db)[0][2] is True


def test_move_category_up_and_down(db):
    add(db, "active")
    add(db, "second")
    first, second = entries_ids(db)

    press(f"ac:mv:{second}:-1")
    assert entries_ids(db) == [second, first]
    press(f"ac:mv:{second}:1")
    assert entries_ids(db) == [first, second]


def test_delete_needs_confirmation(db):
    add(db)
    (entry_id,) = entries_ids(db)

    ask = press(f"ac:del:{entry_id}")
    assert entries_ids(db) == [entry_id]  # nothing removed yet
    assert callback_data(ask.message.last[1]["reply_markup"]) == [f"ac:delok:{entry_id}", f"ac:c:{entry_id}"]

    done = press(f"ac:delok:{entry_id}")
    assert entries_ids(db) == []
    assert "видалено" in done.message.last[0]


def test_missing_category_and_stale_buttons_are_reported(db):
    assert "не знайдено" in press("ac:c:999").message.last[0]
    assert "застаріла" in press("ac:unknown").message.last[0]
    assert "Некоректна" in press("ac:mv:abc:1").message.last[0]


# --- target (FSM) ----------------------------------------------------------------------

def test_change_target_with_typed_number(db):
    add(db, "active", 3)
    (entry_id,) = entries_ids(db)
    state = make_state()

    press(f"ac:tg:{entry_id}", state)
    assert run(state.get_state()) == AutoCopyStates.waiting_for_target.state

    message = FakeMessage("25")
    run(handlers.target_input_handler(message, state))
    assert entries(db)[0][3] == 25
    assert run(state.get_state()) is None
    assert "скопійовано 0 з 25" in message.answers[-1][0]


@pytest.mark.parametrize("text", ["abc", "0", "-5", "10001", "2.5", ""])
def test_invalid_target_keeps_waiting(db, text):
    add(db, "active", 3)
    (entry_id,) = entries_ids(db)
    state = make_state()
    press(f"ac:tg:{entry_id}", state)

    message = FakeMessage(text)
    run(handlers.target_input_handler(message, state))
    assert "Некоректне число" in message.answers[-1][0]
    assert run(state.get_state()) == AutoCopyStates.waiting_for_target.state
    assert entries(db)[0][3] == 3


def test_target_until_funpay_limit_is_null(db):
    add(db, "active", 3)
    (entry_id,) = entries_ids(db)
    state = make_state()
    press(f"ac:tg:{entry_id}", state)

    text, _ = press(f"ac:tgn:{entry_id}", state).message.last
    assert entries(db)[0][3] is None
    assert "до ліміту FunPay" in text
    assert run(state.get_state()) is None


def test_typed_input_ignores_menu_buttons_and_commands():
    assert handlers._is_input(FakeMessage("12"))
    assert not handlers._is_input(FakeMessage("/cancel"))
    assert not handlers._is_input(FakeMessage("🔎 Знайти оригінал"))
    assert not handlers._is_input(FakeMessage("⚙️ Автокопіювання"))


# --- adding a category -------------------------------------------------------------------

def test_add_category_full_flow(db):
    state = make_state()
    press("ac:add", state)
    assert run(state.get_state()) == AutoCopyStates.waiting_for_game_query.state

    message = FakeMessage("Abyss")
    run(handlers.game_query_handler(message, state))
    assert callback_data(message.answers[-1][1]["reply_markup"]) == [f"ac:g:{db.ids['game']}", "ac:list"]

    game = press(f"ac:g:{db.ids['game']}", state)
    buttons = callback_data(game.message.last[1]["reply_markup"])
    # Only active lots subcategories: no chips, no inactive ones.
    assert f"ac:s:{db.ids['active']}" in buttons and f"ac:s:{db.ids['second']}" in buttons
    assert f"ac:s:{db.ids['chips']}" not in buttons and f"ac:s:{db.ids['inactive']}" not in buttons

    press(f"ac:s:{db.ids['second']}", state)
    assert run(state.get_state()) == AutoCopyStates.waiting_for_new_target.state

    target = FakeMessage("7")
    run(handlers.new_target_input_handler(target, state))
    assert run(state.get_state()) == AutoCopyStates.confirming_new_category.state
    assert "7 копій" in target.answers[-1][0]
    assert entries(db) == []  # nothing is added before the confirmation

    done = press("ac:ok", state)
    assert entries(db) == [(db.ids["second"], 1, True, 7)]
    assert "додано" in done.message.last[0]
    assert run(state.get_state()) is None


def test_add_category_without_limit(db):
    state = make_state()
    press(f"ac:s:{db.ids['active']}", state)
    text, _ = press("ac:at:none", state).message.last
    assert "до ліміту FunPay" in text
    press("ac:ok", state)
    assert entries(db) == [(db.ids["active"], 1, True, None)]


def test_add_rejects_category_already_in_queue(db):
    add(db, "active")
    state = make_state()

    game = press(f"ac:g:{db.ids['game']}", state)
    labels = [b.text for row in game.message.last[1]["reply_markup"].inline_keyboard for b in row]
    assert any(label.startswith("✅ ") for label in labels)

    text, _ = press(f"ac:s:{db.ids['active']}", state).message.last
    assert "уже є в черзі" in text
    assert run(state.get_state()) is None
    # The API also refuses a duplicate if two adds race.
    with pytest.raises(service.AutoCopyActionError, match="вже в списку"):
        add(db, "active")


def test_add_rejects_non_lots_and_stale_confirmation(db):
    assert "лише для категорій лотів" in press(f"ac:s:{db.ids['chips']}").message.last[0]
    assert "застаріло" in press("ac:ok").message.last[0]
    assert "застаріло" in press("ac:at:none").message.last[0]
    assert entries(db) == []


def test_game_search_handles_short_and_unknown_queries(db):
    state = make_state()
    run(state.set_state(AutoCopyStates.waiting_for_game_query))
    short = FakeMessage("a")
    run(handlers.game_query_handler(short, state))
    assert "щонайменше 2" in short.answers[-1][0]

    unknown = FakeMessage("Nonexistent game")
    run(handlers.game_query_handler(unknown, state))
    assert "не знайдено" in unknown.answers[-1][0]
    assert run(state.get_state()) == AutoCopyStates.waiting_for_game_query.state


def test_invalid_new_target_keeps_waiting(db):
    state = make_state()
    press(f"ac:s:{db.ids['active']}", state)
    message = FakeMessage("many")
    run(handlers.new_target_input_handler(message, state))
    assert "Некоректне число" in message.answers[-1][0]
    assert run(state.get_state()) == AutoCopyStates.waiting_for_new_target.state


# --- preview -----------------------------------------------------------------------------

def fake_funpay(monkeypatch, ranked):
    monkeypatch.setattr(api, "candidate_overview", lambda db, client, cid, filters, sort, **kwargs:
                        CandidateOverview(total=20, matched=len(ranked), excluded={}, ranked=ranked))
    monkeypatch.setattr(api, "own_seller_id", lambda client: "999")
    monkeypatch.setattr(api, "funpay_client", lambda: contextlib.nullcontext(Client()))


def test_preview_shows_offers_states_and_pages(db, monkeypatch):
    add(db)
    (entry_id,) = entries_ids(db)
    ranked = [offer(i) for i in range(1, 13)] + [offer(13, seller_id="999")]
    fake_funpay(monkeypatch, ranked)

    first = press(f"ac:pv:{entry_id}:0")
    text, kwargs = first.message.last
    assert "під критерії підходять: 13, у черзі на копіювання: 12" in text
    assert "1. " in text and "5. " in text and "6. " not in text
    assert "у черзі №1" in text
    assert callback_data(kwargs["reply_markup"]) == [f"ac:pv:{entry_id}:1", f"ac:c:{entry_id}"]

    last = press(f"ac:pv:{entry_id}:2")
    text, kwargs = last.message.last
    assert "13. " in text and "ваш лот" in text
    assert callback_data(kwargs["reply_markup"]) == [f"ac:pv:{entry_id}:1", f"ac:c:{entry_id}"]


def test_preview_reports_funpay_failure(db, monkeypatch):
    add(db)
    (entry_id,) = entries_ids(db)
    from app.core.errors import ServiceError

    def broken():
        raise ServiceError("Ключ FunPay не налаштовано в .env.", 503)

    monkeypatch.setattr(api, "funpay_client", broken)
    assert "Ключ FunPay не налаштовано" in press(f"ac:pv:{entry_id}:0").message.last[0]


# --- errors and access -----------------------------------------------------------------------

def test_database_error_is_readable(db, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def broken():
        raise OperationalError("select", {}, Exception("down"))

    monkeypatch.setattr(service, "SessionLocal", broken)
    message = FakeMessage("⚙️ Автокопіювання")
    run(handlers.auto_copy_menu_handler(message, make_state()))
    assert "бази даних" in message.answers[-1][0]


def test_auto_copy_router_is_protected_by_access_middleware():
    for observer in (handlers.router.message, handlers.router.callback_query):
        assert any(isinstance(m, AccessMiddleware) for m in observer.middleware._middlewares)


def test_access_middleware_blocks_other_users(monkeypatch):
    monkeypatch.setattr(security.settings, "TELEGRAM_ALLOWED_USER_IDS", "42")
    called = []

    async def handler(event, data):
        called.append(event)

    middleware = AccessMiddleware()
    run(middleware(handler, FakeCallback("ac:off", user_id=7), {}))
    assert called == []
    run(middleware(handler, FakeCallback("ac:off", user_id=42), {}))
    assert len(called) == 1


def test_active_category_is_shown_as_waiting_while_auto_copy_is_off(db):
    add(db)
    text, _ = press("ac:list").message.last
    assert "готова (автокопіювання вимкнене)" in text and "🟢 активна" not in text

    with db.factory() as session:
        session.get(AppSettings, 1).auto_copy_enabled = True
        session.commit()
    text, _ = press("ac:list").message.last
    assert "🟢 активна" in text
