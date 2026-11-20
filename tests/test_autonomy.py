import asyncio
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.errors import ServiceError
from app.db.models import AppSettings, AutoCopyCategory
from app.jobs.guard import CycleGuard
from app.services import auto_copy, competitor_copy


# ---------- a category stopped by an error restarts by itself ----------

@pytest.fixture
def stopped(api_session_factory, catalog, monkeypatch):
    auto_copy.reset_state()
    sent = []
    monkeypatch.setattr(auto_copy, "notify", sent.append)
    with api_session_factory() as db:
        db.add(AppSettings(id=1, auto_copy_enabled=True))
        db.add(AutoCopyCategory(category_id=catalog["active"], status="error",
                                last_error="3 лоти поспіль не вдалося скопіювати",
                                next_try_at=datetime.now(timezone.utc) + timedelta(minutes=45)))
        db.commit()
    category_id = catalog["active"]

    def entry():
        with api_session_factory() as db:
            return db.scalars(select(AutoCopyCategory).where(AutoCopyCategory.category_id == category_id)).one()

    def due():
        with api_session_factory() as db:
            db.scalars(select(AutoCopyCategory)).one().next_try_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

    def recover():
        with api_session_factory() as db:
            auto_copy.recover_errors(db)

    def fail_again():
        with api_session_factory() as db:
            row = db.scalars(select(AutoCopyCategory)).one()
            auto_copy._finish(row, "error", "3 лоти поспіль не вдалося скопіювати")
            db.commit()

    return SimpleNamespace(entry=entry, due=due, recover=recover, fail_again=fail_again, sent=sent)


def test_an_error_category_waits_then_restarts_by_itself(stopped):
    stopped.recover()  # not yet time
    assert stopped.entry().status == "error"
    stopped.due()
    stopped.recover()
    assert stopped.entry().status == "active" and stopped.entry().next_try_at is None


def test_after_a_few_failed_restarts_a_person_is_told_once(stopped):
    for _ in range(auto_copy.ERROR_AUTO_RETRIES):
        stopped.due()
        stopped.recover()
        assert stopped.entry().status == "active"
        stopped.fail_again()  # the category stops again
    for _ in range(3):
        stopped.due()
        stopped.recover()
    assert stopped.entry().status == "error"
    assert len(stopped.sent) == 1 and "не відновилась сама" in stopped.sent[0]


def test_uncertain_saves_are_left_to_their_own_check(stopped, api_session_factory):
    with api_session_factory() as db:
        row = db.scalars(select(AutoCopyCategory)).one()
        row.last_error = f"Лот #5: {auto_copy.UNCERTAIN_PUBLISH_MARKER} не знайдено"
        db.commit()
    stopped.due()
    stopped.recover()
    assert stopped.entry().status == "error"


# ---------- a time limit for one copy ----------

def test_a_copy_that_runs_out_of_time_stops_at_the_next_step():
    competitor_copy._check_deadline(time.monotonic() + 60, "фото")  # in time: nothing happens
    with pytest.raises(competitor_copy.OperationTimeout, match="Повторю пізніше") as error:
        competitor_copy._check_deadline(time.monotonic() - 1, "фото")
    assert error.value.status_code == 504  # a FunPay-side error: retried later, the offer is not skipped


# ---------- a stuck background cycle never blocks the loop ----------

def test_a_stuck_cycle_is_reported_and_cycles_never_overlap():
    async def scenario():
        release = asyncio.Event()
        started = []

        def slow():
            started.append(time.monotonic())
            while not release.is_set():
                time.sleep(0.02)
            return "done"

        loop = asyncio.get_running_loop()
        guard = CycleGuard("Test", timeout=0.1)
        # The cycle runs longer than the timeout: the loop is not blocked...
        assert await guard.run(slow) is None
        assert guard.busy
        # ...and a second cycle does not start while the first one is stuck.
        assert await guard.run(slow) is None
        assert len(started) == 1
        loop.call_soon_threadsafe(release.set)
        for _ in range(100):
            if not guard.busy:
                break
            await asyncio.sleep(0.02)
        # The finished cycle can be followed by a new one.
        release.clear()
        release.set()
        assert await guard.run(slow) == "done"

    asyncio.run(scenario())


def test_a_normal_cycle_returns_its_result():
    async def scenario():
        guard = CycleGuard("Test", timeout=5)
        return await guard.run(lambda value: value * 2, 21)

    assert asyncio.run(scenario()) == 42


# ---------- the page shows what each category does ----------

def test_the_api_says_what_a_category_is_waiting_for(client, api_session_factory, catalog, monkeypatch):
    now = datetime.now(timezone.utc)
    with api_session_factory() as db:
        db.add(AppSettings(id=1, auto_copy_enabled=True))
        db.add(AutoCopyCategory(category_id=catalog["active"], status="active"))
        db.commit()

    def kind():
        return client.get("/api/auto-copy").json()["categories"][0]["wait_kind"]

    monkeypatch.setattr("app.api.auto_copy.publish_pacing.wait_seconds", lambda db: 0.0)
    assert kind() == "ready"
    monkeypatch.setattr("app.api.auto_copy.publish_pacing.wait_seconds", lambda db: 30.0)
    assert kind() == "pacing"

    monkeypatch.setattr("app.api.auto_copy.funpay_paused_until", lambda: now + timedelta(minutes=3))
    assert kind() == "rate_limit"
    monkeypatch.setattr("app.api.auto_copy.funpay_paused_until", lambda: None)

    with api_session_factory() as db:
        row = db.scalars(select(AutoCopyCategory)).one()
        row.next_try_at, row.last_error = now + timedelta(minutes=10), "AI: ліміт"
        db.commit()
    assert kind() == "ai"
    with api_session_factory() as db:
        row = db.scalars(select(AutoCopyCategory)).one()
        row.status, row.next_try_at = "error", now + timedelta(minutes=30)
        db.commit()
    assert kind() == "auto_retry"
    with api_session_factory() as db:
        db.scalars(select(AutoCopyCategory)).one().next_try_at = None
        db.commit()
    assert kind() == "needs_attention"
    with api_session_factory() as db:
        db.get(AppSettings, 1).auto_copy_enabled = False
        db.commit()
    assert kind() is None  # nothing runs while auto-copy is off
