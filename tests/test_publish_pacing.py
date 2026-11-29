from datetime import datetime, timedelta, timezone
import logging
import re

import pytest
from sqlalchemy import select

from app.core.errors import ServiceError
from app.db.models import Publication
from app.services import publish_pacing
from tests.test_publication_worker import run, session_factory  # noqa: F401 (fixture)
from app.services.funpay_publisher import PublishResult


@pytest.fixture(autouse=True)
def pacing_settings(monkeypatch):
    monkeypatch.setattr(publish_pacing.settings, "PUBLISH_MIN_DELAY_SECONDS", 30)
    monkeypatch.setattr(publish_pacing.settings, "PUBLISH_MAX_DELAY_SECONDS", 120)
    monkeypatch.setattr(publish_pacing.settings, "PUBLISH_DAILY_LIMIT", 3)


def add_published(db, seconds_ago):
    pub = db.scalars(select(Publication)).first()
    clone = Publication(draft_id=pub.draft_id, status="published",
                        published_at=datetime.now(timezone.utc) - timedelta(seconds=seconds_ago))
    db.add(clone)
    db.commit()


def test_gap_is_random_but_stable_and_in_range():
    base = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
    gaps = [publish_pacing.gap_after(base + timedelta(minutes=i)) for i in range(20)]
    assert all(30 <= g <= 120 for g in gaps)
    assert len({round(g, 3) for g in gaps}) > 10  # really varies
    assert publish_pacing.gap_after(base) == publish_pacing.gap_after(base)  # stable


def test_wait_after_recent_publication_and_free_after_max_delay(session_factory):
    with session_factory() as db:
        assert publish_pacing.wait_seconds(db) == 0
        add_published(db, seconds_ago=5)
        assert 0 < publish_pacing.wait_seconds(db) <= 115
        with pytest.raises(ServiceError, match="Антиспам-пауза") as error:
            publish_pacing.ensure_allowed(db)
        assert error.value.status_code == 429


def test_old_publication_does_not_block(session_factory):
    with session_factory() as db:
        add_published(db, seconds_ago=121)
        assert publish_pacing.blocking_reason(db) is None


def test_in_memory_save_blocks_even_without_published_at(session_factory):
    publish_pacing.record_save()  # e.g. uncertain save that never got published_at
    with session_factory() as db:
        assert publish_pacing.wait_seconds(db) > 0
        assert publish_pacing.saves_last_24h(db) == 1


def test_daily_limit(session_factory):
    with session_factory() as db:
        for minutes in (200, 300, 400):
            add_published(db, seconds_ago=minutes * 60)
        assert publish_pacing.saves_last_24h(db) == 3
        reason = publish_pacing.blocking_reason(db)
        assert "ліміт 3" in reason
        assert publish_pacing.english_blocking_reason(reason) == (
            "Daily publication limit of 3 per 24 hours reached "
            "(FunPay rate-limit protection). Change it in Auto-copy > Pause and limit."
        )


def test_auto_copy_wait_log_is_english_for_generated_anti_spam_reason(
    session_factory, monkeypatch, caplog
):
    from app.jobs.auto_copy import _log_outcome

    monkeypatch.setattr(publish_pacing.settings, "PUBLISH_DAILY_LIMIT", 0)
    monkeypatch.setattr(publish_pacing, "wait_seconds", lambda db: 22)
    with session_factory() as db:
        reason = publish_pacing.blocking_reason(db)

    assert reason == "Антиспам-пауза: наступну публікацію можна зробити через 23 с."
    with caplog.at_level(logging.INFO, logger="app.jobs.auto_copy"):
        _log_outcome(f"waiting: {reason}")

    message = next(record.getMessage() for record in caplog.records
                   if record.name == "app.jobs.auto_copy")
    assert message == "Auto-copy: waiting: Anti-spam cooldown: next publication is available in 23 s."
    assert not re.search(r"[А-Яа-яІіЇїЄєҐґ]", message)


def test_daily_limit_ignores_older_than_24h(session_factory):
    with session_factory() as db:
        for hours in (25, 30, 48):
            add_published(db, seconds_ago=hours * 3600)
        assert publish_pacing.saves_last_24h(db) == 0
        assert publish_pacing.blocking_reason(db) is None


def test_only_one_publish_at_a_time():
    with publish_pacing.exclusive_publish():
        with pytest.raises(ServiceError) as error:
            with publish_pacing.exclusive_publish():
                pass
        assert error.value.status_code == 409
        with publish_pacing.try_exclusive_publish() as acquired:
            assert acquired is False
    with publish_pacing.try_exclusive_publish() as acquired:
        assert acquired is True


def published(request, before_save=None):
    publish_pacing.record_save()
    return PublishResult(offer_id=555, url="https://funpay.com/lots/offer?id=555")


def test_paced_worker_waits_then_publishes_one(session_factory):
    with session_factory() as db:
        add_published(db, seconds_ago=5)
    assert run(session_factory, published, pacing=True) == 0
    assert get_publication_status(session_factory) == "pending"


def test_paced_worker_publishes_when_allowed(session_factory):
    assert run(session_factory, published, pacing=True) == 1
    assert get_publication_status(session_factory) == "published"
    # Right after it the random pause applies.
    with session_factory() as db:
        assert publish_pacing.wait_seconds(db) > 0


def get_publication_status(session_factory):
    with session_factory() as db:
        return db.scalars(select(Publication.status).order_by(Publication.id)).first()


def test_ui_values_override_env_defaults(session_factory):
    from app.db.models import AppSettings
    with session_factory() as db:
        assert publish_pacing.limits(db).from_ui is False
        db.add(AppSettings(id=1, publish_min_delay_seconds=300, publish_max_delay_seconds=600,
                           publish_daily_limit=1))
        db.commit()
        current = publish_pacing.limits(db)
        assert (current.min_delay_seconds, current.max_delay_seconds, current.daily_limit) == (300, 600, 1)
        add_published(db, seconds_ago=200)  # within the new 300-600 s pause
        assert publish_pacing.wait_seconds(db) >= 100
        assert "ліміт 1" in publish_pacing.blocking_reason(db)


def test_pacing_api_set_validate_and_reset(client):
    state = client.get("/api/auto-copy").json()["pacing"]
    assert state["custom"] is False and state["min_delay_seconds"] == 30

    state = client.put("/api/auto-copy/pacing", json={
        "min_delay_seconds": 120, "max_delay_seconds": 300, "daily_limit": 20}).json()["pacing"]
    assert (state["min_delay_seconds"], state["max_delay_seconds"], state["daily_limit"], state["custom"]) == (
        120, 300, 20, True)
    assert client.get("/api/settings/background").json()["pacing"] == {
        "min_delay_seconds": 120, "max_delay_seconds": 300, "daily_limit": 20}

    bad = client.put("/api/auto-copy/pacing", json={
        "min_delay_seconds": 500, "max_delay_seconds": 100, "daily_limit": 20})
    assert bad.status_code == 422
    assert client.put("/api/auto-copy/pacing", json={
        "min_delay_seconds": -1, "max_delay_seconds": 100, "daily_limit": 20}).status_code == 422

    state = client.delete("/api/auto-copy/pacing").json()["pacing"]
    assert state["custom"] is False and state["max_delay_seconds"] == 120
