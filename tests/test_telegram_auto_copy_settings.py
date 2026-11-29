"""Telegram auto-copy: copy price multiplier, pacing, and the bot inside the server."""

import asyncio
import multiprocessing
from decimal import Decimal

import pytest

from app.db.models import AppSettings
from app.services import publish_pacing
from app.telegram import auto_copy as service
from app.telegram import auto_copy_handlers as handlers
from app.telegram import main as telegram_main
from app.telegram.states import AutoCopyStates
from tests.test_telegram_auto_copy import (  # noqa: F401  (db is a fixture)
    FakeMessage,
    callback_data,
    db,
    make_state,
    press,
    run,
)


def app_settings(db):
    with db.factory() as session:
        row = session.get(AppSettings, 1)
        return {
            "multiplier": row.copy_price_multiplier if row else None,
            "pacing": (
                row.publish_min_delay_seconds,
                row.publish_max_delay_seconds,
                row.publish_daily_limit,
            ) if row else (None, None, None),
        }


# --- multiplier -----------------------------------------------------------------------------

def test_menu_has_price_and_pacing_buttons(db):
    _, kwargs = press("ac:menu").message.last
    assert {"ac:pm", "ac:pc"} <= set(callback_data(kwargs["reply_markup"]))


def test_multiplier_screen_and_presets(db):
    text, kwargs = press("ac:pm").message.last
    assert "Зараз: <b>×1</b>" in text
    buttons = callback_data(kwargs["reply_markup"])
    assert ["ac:pms:1", "ac:pms:1.1", "ac:pms:1.2", "ac:pms:1.3", "ac:pms:1.5"] == buttons[:5]

    text, _ = press("ac:pms:1.2").message.last
    assert app_settings(db)["multiplier"] == Decimal("1.2")
    assert "×1.2" in text and "120.00" in text

    press("ac:pms:1")
    assert app_settings(db)["multiplier"] is None  # 1 = same price as the competitor
    assert "Некоректна" in press("ac:pms:9").message.last[0]


def test_multiplier_typed_value(db):
    state = make_state()
    press("ac:pmi", state)
    assert run(state.get_state()) == AutoCopyStates.waiting_for_multiplier.state

    message = FakeMessage("×1,25")
    run(handlers.multiplier_input_handler(message, state))
    assert app_settings(db)["multiplier"] == Decimal("1.25")
    assert run(state.get_state()) is None


@pytest.mark.parametrize("text", ["0.4", "6", "abc", "1.2345", "", "nan"])
def test_invalid_multiplier_keeps_waiting(db, text):
    state = make_state()
    press("ac:pmi", state)
    message = FakeMessage(text)
    run(handlers.multiplier_input_handler(message, state))
    assert "Некоректний множник" in message.answers[-1][0]
    assert run(state.get_state()) == AutoCopyStates.waiting_for_multiplier.state
    assert app_settings(db)["multiplier"] is None


# --- pacing -----------------------------------------------------------------------------------

def test_pacing_screen_shows_values(db):
    text, kwargs = press("ac:pc").message.last
    current = publish_pacing.limits(None)
    assert "Пауза між лотами і денний ліміт" in text
    assert "типові з .env" in text
    assert f"Ліміт за 24 год: {current.daily_limit}" in text
    assert callback_data(kwargs["reply_markup"])[:3] == ["ac:pcv:lo", "ac:pcv:hi", "ac:pcv:day"]
    assert "ac:pcr" not in callback_data(kwargs["reply_markup"])  # nothing to reset yet


def test_change_pacing_values_one_by_one(db):
    state = make_state()
    press("ac:pcv:hi", state)
    assert run(state.get_state()) == AutoCopyStates.waiting_for_pacing_value.state
    run(handlers.pacing_value_handler(FakeMessage("200"), state))
    press("ac:pcv:lo", state)
    run(handlers.pacing_value_handler(FakeMessage("40"), state))
    press("ac:pcv:day", state)
    message = FakeMessage("15")
    run(handlers.pacing_value_handler(message, state))

    min_delay, max_delay, daily = app_settings(db)["pacing"]
    assert (min_delay, max_delay, daily) == (40, 200, 15)
    assert "свої" in message.answers[-1][0]
    assert run(state.get_state()) is None


def test_pause_from_above_pause_to_is_refused(db):
    state = make_state()
    press("ac:pcv:hi", state)
    run(handlers.pacing_value_handler(FakeMessage("60"), state))
    press("ac:pcv:lo", state)
    message = FakeMessage("90")
    run(handlers.pacing_value_handler(message, state))
    assert "не може бути більшою" in message.answers[-1][0]
    assert run(state.get_state()) == AutoCopyStates.waiting_for_pacing_value.state
    assert app_settings(db)["pacing"][1] == 60


@pytest.mark.parametrize("code,text", [("lo", "-1"), ("lo", "abc"), ("hi", "90000"), ("day", "10001"), ("day", "2.5")])
def test_invalid_pacing_value_keeps_waiting(db, code, text):
    state = make_state()
    press(f"ac:pcv:{code}", state)
    message = FakeMessage(text)
    run(handlers.pacing_value_handler(message, state))
    assert "Некоректне значення" in message.answers[-1][0]
    assert run(state.get_state()) == AutoCopyStates.waiting_for_pacing_value.state


def test_reset_pacing_needs_confirmation(db):
    state = make_state()
    press("ac:pcv:day", state)
    run(handlers.pacing_value_handler(FakeMessage("5"), state))

    _, kwargs = press("ac:pc").message.last
    assert "ac:pcr" in callback_data(kwargs["reply_markup"])
    ask = press("ac:pcr")
    assert callback_data(ask.message.last[1]["reply_markup"]) == ["ac:pcr!", "ac:pc"]
    assert app_settings(db)["pacing"][2] == 5

    press("ac:pcr!")
    assert app_settings(db)["pacing"] == (None, None, None)


def test_stale_pacing_input_is_reset(db):
    state = make_state()
    run(state.set_state(AutoCopyStates.waiting_for_pacing_value))
    message = FakeMessage("10")
    run(handlers.pacing_value_handler(message, state))
    assert "застаріла" in message.answers[-1][0]
    assert run(state.get_state()) is None


# --- the bot inside the web server -------------------------------------------------------------

def test_bot_runs_in_server_only_when_configured(monkeypatch):
    settings = telegram_main.settings
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "1:token")
    monkeypatch.setattr(settings, "TELEGRAM_ALLOWED_USER_IDS", "42")
    monkeypatch.setattr(settings, "TELEGRAM_BOT_IN_SERVER", True)
    assert telegram_main.runs_in_server()

    monkeypatch.setattr(settings, "TELEGRAM_BOT_IN_SERVER", False)
    assert not telegram_main.runs_in_server()

    monkeypatch.setattr(settings, "TELEGRAM_BOT_IN_SERVER", True)
    monkeypatch.setattr(settings, "TELEGRAM_ALLOWED_USER_IDS", None)
    assert not telegram_main.runs_in_server()  # never start a bot anyone could control


def test_only_one_polling_process_can_claim_a_token():
    with telegram_main._claim_polling_process("test-token-never-sent"):
        with pytest.raises(telegram_main.TelegramPollingConflict, match="Telegram polling"):
            with telegram_main._claim_polling_process("test-token-never-sent"):
                pass


def _hold_polling_slot(ready, release):
    with telegram_main._claim_polling_process("cross-process-test-token"):
        ready.set()
        release.wait(60)


def test_polling_file_lock_blocks_a_second_process():
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    process = context.Process(target=_hold_polling_slot, args=(ready, release))
    process.start()
    try:
        # A spawned Python imports the whole app first: give a slow machine time.
        assert ready.wait(60)
        with pytest.raises(telegram_main.TelegramPollingConflict):
            with telegram_main._claim_polling_process("cross-process-test-token"):
                pass
    finally:
        release.set()
        process.join(10)
        if process.is_alive():
            process.terminate()
            process.join()
    assert process.exitcode == 0


def test_dispatcher_is_built_once_with_auto_copy_first():
    dispatcher = telegram_main.build_dispatcher()
    assert telegram_main.build_dispatcher() is dispatcher
    assert [router.name for router in dispatcher.sub_routers][0] == "auto_copy"


def test_bot_error_does_not_stop_the_server(monkeypatch, caplog):
    seen = {}

    async def broken_bot(handle_signals=True):
        seen["handle_signals"] = handle_signals
        raise RuntimeError("telegram down")

    monkeypatch.setattr(telegram_main, "run_bot", broken_bot)
    asyncio.run(telegram_main.run_in_server())  # must not raise
    assert seen == {"handle_signals": False}
    assert "web server keeps running" in caplog.text


def test_server_stop_cancels_the_bot(monkeypatch):
    async def endless_bot(handle_signals=True):
        await asyncio.sleep(3600)

    monkeypatch.setattr(telegram_main, "run_bot", endless_bot)

    async def scenario():
        task = asyncio.create_task(telegram_main.run_in_server())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
