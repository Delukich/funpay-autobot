
import asyncio
from types import SimpleNamespace

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.telegram import handlers
from app.telegram.states import OriginalsStates


class FakeMessage:
    def __init__(self, text):
        self.text = text
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))


def make_state():
    storage = MemoryStorage()
    state = FSMContext(
        storage=storage,
        key=StorageKey(bot_id=1, chat_id=1, user_id=1),
    )
    return state


def test_no_matches_keeps_search_state(monkeypatch):
    async def fake_search(title):
        return []

    monkeypatch.setattr(handlers, "search_originals", fake_search)

    async def run():
        state = make_state()
        await state.set_state(OriginalsStates.waiting_for_title)
        message = FakeMessage("Unknown listing")

        await handlers.originals_search_handler(message, state)

        assert await state.get_state() == OriginalsStates.waiting_for_title.state
        assert len(message.answers) == 2

    asyncio.run(run())


def test_successful_search_clears_state(monkeypatch):
    async def fake_search(title):
        return [
            SimpleNamespace(
                match="exact",
                score=1.0,
                draft=SimpleNamespace(
                    id=123,
                    title="Test listing",
                    source_offer_id=456,
                ),
            )
        ]

    monkeypatch.setattr(handlers, "search_originals", fake_search)

    async def run():
        state = make_state()
        await state.set_state(OriginalsStates.waiting_for_title)
        message = FakeMessage("Test listing")

        await handlers.originals_search_handler(message, state)

        assert await state.get_state() is None
        assert len(message.answers) == 2
        assert message.answers[-1][1].get("reply_markup") is not None

    asyncio.run(run())


def test_empty_message_keeps_search_state():
    async def run():
        state = make_state()
        await state.set_state(OriginalsStates.waiting_for_title)
        message = FakeMessage("   ")

        await handlers.originals_search_handler(message, state)

        assert await state.get_state() == OriginalsStates.waiting_for_title.state
        assert len(message.answers) == 1

    asyncio.run(run())


def test_search_error_keeps_search_state(monkeypatch):
    async def fake_search(title):
        raise RuntimeError("Database unavailable")

    monkeypatch.setattr(handlers, "search_originals", fake_search)

    async def run():
        state = make_state()
        await state.set_state(OriginalsStates.waiting_for_title)
        message = FakeMessage("Test listing")

        await handlers.originals_search_handler(message, state)

        assert await state.get_state() == OriginalsStates.waiting_for_title.state
        assert len(message.answers) == 2

    asyncio.run(run())
