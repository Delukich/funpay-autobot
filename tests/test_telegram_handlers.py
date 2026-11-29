
import asyncio
from types import SimpleNamespace

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.core.i18n import translate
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
        translated = translate(message.answers[-1][0], "en")
        assert translated.startswith("Matches found:")
        assert "Original ID: 456" in translated

    asyncio.run(run())


def test_original_details_translation_includes_seller_profile(monkeypatch):
    class FakeCallbackMessage:
        def __init__(self):
            self.answers = []

        async def answer(self, text, **kwargs):
            self.answers.append((text, kwargs))

    class FakeCallback:
        def __init__(self):
            self.data = "orig:123"
            self.message = FakeCallbackMessage()

        async def answer(self):
            pass

    async def get_details(draft_id):
        return {
            "title": "Test listing",
            "available": True,
            "seller": "Seller",
            "seller_url": "https://example.test/profile",
            "price": "10",
            "currency": "USD",
            "amount": 1,
            "auto_delivery": True,
            "params": {},
            "short_description": "",
            "description": "",
            "url": "https://example.test/listing",
            "images": [],
        }

    monkeypatch.setattr(handlers, "get_original_details_for_draft", get_details)
    callback = FakeCallback()

    asyncio.run(handlers.original_details_handler(callback))

    translated = translate(callback.message.answers[0][0], "en")
    assert "Seller: Seller - <a href=\"https://example.test/profile\">Profile</a>" in translated
    assert "Status: Available" in translated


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
