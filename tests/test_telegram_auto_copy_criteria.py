"""Telegram auto-copy: criteria, order of choice and restart of a category."""

import pytest

from app.db.models import AppSettings, AutoCopyCategory
from app.telegram import auto_copy_handlers as handlers
from app.telegram.states import AutoCopyStates
from tests.test_telegram_auto_copy import (  # noqa: F401  (db is a fixture)
    FakeMessage,
    add,
    callback_data,
    db,
    entries_ids,
    make_state,
    press,
    run,
)


def filters_of(db, entry_id):
    with db.factory() as session:
        return dict(session.get(AutoCopyCategory, entry_id).filters or {})


def test_card_opens_criteria_screen(db):
    add(db)
    (entry_id,) = entries_ids(db)
    card = press(f"ac:c:{entry_id}")
    assert f"ac:cr:{entry_id}" in callback_data(card.message.last[1]["reply_markup"])

    text, kwargs = press(f"ac:cr:{entry_id}").message.last
    assert "Критерії" in text and "Зараз:" in text
    buttons = callback_data(kwargs["reply_markup"])
    for code in ("rmin", "rmax", "vmin", "vmax", "pmin", "pmax"):
        assert f"ac:cn:{entry_id}:{code}" in buttons
    assert {f"ac:ct:{entry_id}:on", f"ac:ct:{entry_id}:ad", f"ac:ct:{entry_id}:rent",
            f"ac:cb:{entry_id}", f"ac:so:{entry_id}", f"ac:cm:{entry_id}"} <= set(buttons)
    assert all(len(data.encode()) <= 64 for data in buttons)


def test_set_number_criteria_by_typing(db):
    add(db)
    (entry_id,) = entries_ids(db)
    state = make_state()

    press(f"ac:cn:{entry_id}:rmin", state)
    assert run(state.get_state()) == AutoCopyStates.waiting_for_criteria_value.state
    message = FakeMessage("4")
    run(handlers.criteria_value_handler(message, state))
    assert filters_of(db, entry_id)["min_rating"] == 4
    assert run(state.get_state()) is None
    assert "рейтинг від 4★" in message.answers[-1][0]

    press(f"ac:cn:{entry_id}:pmax", state)
    run(handlers.criteria_value_handler(FakeMessage("12,50"), state))
    assert filters_of(db, entry_id)["max_price"] == "12.50"


@pytest.mark.parametrize("code,text", [
    ("rmin", "6"), ("rmin", "4.5"), ("vmin", "-1"), ("vmin", "abc"),
    ("pmin", "1.234"), ("pmin", "-3"), ("pmin", "x"), ("pmin", "nan"),
])
def test_invalid_criteria_value_keeps_waiting(db, code, text):
    add(db)
    (entry_id,) = entries_ids(db)
    state = make_state()
    press(f"ac:cn:{entry_id}:{code}", state)
    before = filters_of(db, entry_id)

    message = FakeMessage(text)
    run(handlers.criteria_value_handler(message, state))
    assert "Некоректне значення" in message.answers[-1][0]
    assert run(state.get_state()) == AutoCopyStates.waiting_for_criteria_value.state
    assert filters_of(db, entry_id) == before


def test_low_above_high_is_refused_like_in_the_web_panel(db):
    add(db)
    (entry_id,) = entries_ids(db)
    state = make_state()
    press(f"ac:cn:{entry_id}:vmax", state)
    run(handlers.criteria_value_handler(FakeMessage("10"), state))

    press(f"ac:cn:{entry_id}:vmin", state)
    message = FakeMessage("50")
    run(handlers.criteria_value_handler(message, state))
    assert "більша за верхню" in message.answers[-1][0]
    assert run(state.get_state()) == AutoCopyStates.waiting_for_criteria_value.state
    assert filters_of(db, entry_id).get("min_reviews") is None


def test_clear_number_criteria(db):
    add(db)
    (entry_id,) = entries_ids(db)
    state = make_state()
    press(f"ac:cn:{entry_id}:rmin", state)
    run(handlers.criteria_value_handler(FakeMessage("3"), state))

    press(f"ac:cn:{entry_id}:rmin", state)
    press(f"ac:cx:{entry_id}:rmin", state)
    assert filters_of(db, entry_id)["min_rating"] is None
    assert run(state.get_state()) is None


def test_toggle_flags(db):
    add(db)
    (entry_id,) = entries_ids(db)
    _, kwargs = press(f"ac:ct:{entry_id}:on").message.last
    assert filters_of(db, entry_id)["online_only"] is True
    labels = [b.text for row in kwargs["reply_markup"].inline_keyboard for b in row]
    assert "✅ Лише продавці онлайн" in labels
    press(f"ac:ct:{entry_id}:on")
    assert filters_of(db, entry_id)["online_only"] is False
    press(f"ac:ct:{entry_id}:rent")
    assert filters_of(db, entry_id)["skip_rentals"] is True
    assert "Некоректна" in press(f"ac:ct:{entry_id}:zzz").message.last[0]


def test_blocklist_adds_without_duplicates_and_clears(db):
    add(db)
    (entry_id,) = entries_ids(db)
    state = make_state()

    press(f"ac:cb:{entry_id}", state)
    run(handlers.blocklist_handler(FakeMessage("Seller1, 12345"), state))
    press(f"ac:cb:{entry_id}", state)
    message = FakeMessage("seller1\nhttps://funpay.com/users/777/")
    run(handlers.blocklist_handler(message, state))
    assert filters_of(db, entry_id)["seller_blocklist"].split("\n") == [
        "Seller1", "12345", "https://funpay.com/users/777/",
    ]
    assert "3 записів" in message.answers[-1][0]

    press(f"ac:cbx:{entry_id}")
    assert filters_of(db, entry_id)["seller_blocklist"] == ""


def test_empty_blocklist_message_keeps_waiting(db):
    add(db)
    (entry_id,) = entries_ids(db)
    state = make_state()
    press(f"ac:cb:{entry_id}", state)
    run(handlers.blocklist_handler(FakeMessage(" , "), state))
    assert run(state.get_state()) == AutoCopyStates.waiting_for_blocklist.state


def test_sort_order(db):
    add(db)
    (entry_id,) = entries_ids(db)
    screen = press(f"ac:so:{entry_id}")
    assert callback_data(screen.message.last[1]["reply_markup"])[:3] == [
        f"ac:sos:{entry_id}:strongest", f"ac:sos:{entry_id}:cheapest", f"ac:sos:{entry_id}:reviews",
    ]
    press(f"ac:sos:{entry_id}:cheapest")
    with db.factory() as session:
        assert session.get(AutoCopyCategory, entry_id).sort_by == "cheapest"
    assert "Некоректна" in press(f"ac:sos:{entry_id}:random").message.last[0]


def test_reset_to_market_filter_needs_confirmation(db):
    add(db)
    (entry_id,) = entries_ids(db)
    press(f"ac:ct:{entry_id}:on")
    with db.factory() as session:
        session.get(AppSettings, 1).market_filters = {"min_reviews": 20}
        session.commit()

    ask = press(f"ac:cm:{entry_id}")
    assert filters_of(db, entry_id)["online_only"] is True
    assert callback_data(ask.message.last[1]["reply_markup"]) == [f"ac:cm!:{entry_id}", f"ac:cr:{entry_id}"]

    press(f"ac:cm!:{entry_id}")
    assert filters_of(db, entry_id)["online_only"] is False
    assert filters_of(db, entry_id)["min_reviews"] == 20


def test_restart_button_and_confirmation(db):
    add(db)
    (entry_id,) = entries_ids(db)
    card = press(f"ac:c:{entry_id}")
    assert f"ac:rs:{entry_id}" not in callback_data(card.message.last[1]["reply_markup"])

    with db.factory() as session:
        entry = session.get(AutoCopyCategory, entry_id)
        entry.status, entry.skipped_offer_ids, entry.last_error = "exhausted", [5, 6], "Немає нових лотів"
        session.commit()
    card = press(f"ac:c:{entry_id}")
    assert f"ac:rs:{entry_id}" in callback_data(card.message.last[1]["reply_markup"])

    ask = press(f"ac:rs:{entry_id}")
    assert "2 пропущених" in ask.message.last[0]
    with db.factory() as session:
        assert session.get(AutoCopyCategory, entry_id).status == "exhausted"

    press(f"ac:rs!:{entry_id}")
    with db.factory() as session:
        entry = session.get(AutoCopyCategory, entry_id)
        assert (entry.status, entry.skipped_offer_ids, entry.last_error) == ("active", None, None)


def test_add_and_configure_opens_criteria(db):
    state = make_state()
    press(f"ac:s:{db.ids['active']}", state)
    press("ac:at:none", state)
    done = press("ac:okc", state)
    (entry_id,) = entries_ids(db)
    text, kwargs = done.message.last
    assert "додано" in text and "Критерії" in text
    assert f"ac:cn:{entry_id}:rmin" in callback_data(kwargs["reply_markup"])
    assert "застаріло" in press("ac:okc").message.last[0]


def test_stale_criteria_input_is_reset(db):
    state = make_state()
    run(state.set_state(AutoCopyStates.waiting_for_criteria_value))
    message = FakeMessage("4")
    run(handlers.criteria_value_handler(message, state))
    assert "застаріла" in message.answers[-1][0]
    assert run(state.get_state()) is None
