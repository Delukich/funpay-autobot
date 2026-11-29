from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db.models import AppSettings, AutoCopyCategory, ListingDraft, Publication
from app.integrations.funpay.market import MarketOffer
from app.jobs.original_watch import _log_result
from app.services import auto_copy, original_watch as ow
from app.services.funpay_publisher import PermanentPublishError
from app.services.market import MarketError

NOT_FOUND = "<html><head><title>Пропозицію не знайдено / FunPay</title></head></html>"


class FakeClient:
    """probe_offer answers come from `script`: offer_id -> list of (status, body)."""

    def __init__(self, script=None):
        self.script = script or {}
        self.probed = []

    def probe_offer(self, offer_id):
        self.probed.append(offer_id)
        answers = self.script.get(offer_id, [(200, "<html>ok</html>")])
        return answers.pop(0) if len(answers) > 1 else answers[0]


GONE = (404, NOT_FOUND)
ALIVE = (200, "<html>ok</html>")


def add_copy(db, source_id, offer_id, category_id, **fields):
    draft = ListingDraft(title=f"Copy {offer_id}", description="d", source_offer_id=source_id,
                         source_kind="competitor", funpay_subcategory_id=category_id, status="published")
    db.add(draft)
    db.flush()
    publication = Publication(draft_id=draft.id, status="published", funpay_offer_id=offer_id,
                              funpay_node_id=3486, offer_state="active", **fields)
    db.add(publication)
    db.commit()
    return publication.id


@pytest.fixture
def env(api_session_factory, catalog, monkeypatch):
    monkeypatch.setattr(ow.publish_pacing, "try_exclusive_publish", ow.publish_pacing.try_exclusive_publish)
    # Cooldowns are intentionally process-wide in production; isolate each
    # test so one rate-limit scenario cannot affect later cases.
    monkeypatch.setattr(ow, "_probe_pacer", ow._AdaptiveProbePacer())
    state = SimpleNamespace(deleted=[], notes=[], pool=[MarketOffer(offer_id=900, url="")],
                            delete_error=None, factory=api_session_factory, catalog=catalog,
                            logged_in=True, events=[])

    def fake_delete(client, node_id, offer_id):
        if state.delete_error:
            raise state.delete_error
        state.deleted.append(offer_id)
        state.events.append(("delete", offer_id))

    monkeypatch.setattr(ow, "delete_offer", fake_delete)
    monkeypatch.setattr(ow.funpay_session, "ensure", lambda client, notify=None: state.logged_in)
    state.logged_in = True
    state.ow = ow
    state.published = []      # competitor offers copied as replacements
    state.copy_errors = {}    # competitor offer id -> exception
    ow._replacement_skips.clear()
    ow._replacement_refusals.clear()

    def fake_candidates(db, client, category_id):
        if isinstance(state.pool, Exception):
            raise state.pool
        return list(state.pool)

    def fake_copy(db, client, category_id, offer_id, texts=None):
        if offer_id in state.copy_errors:
            raise state.copy_errors[offer_id]
        state.published.append(offer_id)
        state.events.append(("publish", offer_id))
        return {"offer_id": 7000 + offer_id, "status": "published", "reused": False}

    monkeypatch.setattr(ow, "_replacement_candidates", fake_candidates)
    monkeypatch.setattr(ow.competitor_copy, "copy_and_publish_source_offer", fake_copy)
    monkeypatch.setattr(ow, "_replacement_is_available", lambda *args: True)

    def setup(mode="replace", auto_copy_enabled=True, in_queue=True, category_status="done", delete_first=False):
        with api_session_factory() as db:
            db.add(AppSettings(id=1, original_watch_mode=mode, auto_copy_enabled=auto_copy_enabled,
                               replace_delete_first=delete_first))
            if in_queue:
                db.add(AutoCopyCategory(category_id=catalog["active"], status=category_status))
            db.commit()

    def run(client, **kwargs):
        with api_session_factory() as db:
            return ow.run_pass(db, client, state.notes.append, sleep=lambda s: None, **kwargs)

    def publication(pub_id):
        with api_session_factory() as db:
            return db.get(Publication, pub_id)

    def make_due(pub_id):
        with api_session_factory() as db:
            db.get(Publication, pub_id).original_next_check_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

    state.setup, state.run, state.publication, state.make_due = setup, run, publication, make_due
    return state


def test_classify_only_trusts_404_not_found_page():
    c = lambda status, body="": SimpleNamespace(probe_offer=lambda offer_id: (status, body))
    assert ow.classify(c(200), 1) == "alive"
    assert ow.classify(c(404, NOT_FOUND), 1) == "gone"
    assert ow.classify(c(404, "<title>Offer not found / FunPay</title>"), 1) == "gone"
    assert ow.classify(c(404, "<html>something else</html>"), 1) == "unknown"
    assert ow.classify(c(502, NOT_FOUND), 1) == "unknown"
    assert ow.classify(c(403, "forbidden"), 1) == "unknown"
    with pytest.raises(ow.RateLimited):
        ow.classify(c(429), 1)

    def boom(offer_id):
        raise TimeoutError()

    assert ow.classify(SimpleNamespace(probe_offer=boom), 1) == "unknown"


def test_off_mode_does_nothing(env):
    env.setup(mode="off")
    with env.factory() as db:
        add_copy(db, 70, 1001, env.catalog["active"])
    client = FakeClient({70: [GONE]})
    assert env.run(client).notes == ["режим вимкнено"]
    assert client.probed == []


def test_alive_original_is_rechecked_later(env):
    env.setup()
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"])
    result = env.run(FakeClient({70: [ALIVE]}))
    assert (result.checked, result.alive) == (1, 1)
    p = env.publication(pub)
    assert p.original_state == "alive" and p.original_gone_checks == 0
    assert p.original_next_check_at is not None
    # Not due again right away.
    assert env.run(FakeClient()).checked == 0


def test_gone_needs_two_confirmations_before_anything_happens(env):
    env.setup()
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"])
    first = env.run(FakeClient({70: [GONE]}))
    assert (first.suspect, first.gone, first.replaced) == (1, 0, 0)
    assert env.publication(pub).original_state == "suspect"
    assert env.deleted == [] and env.published == [] and env.notes == []

    env.make_due(pub)
    second = env.run(FakeClient({70: [GONE]}))
    assert (second.gone, second.replaced) == (1, 1)
    assert env.published == [900] and env.deleted == [1001]


def test_replace_publishes_new_copy_first_then_deletes_old(env):
    env.setup()
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1, original_state="suspect")
    env.make_due(pub)
    result = env.run(FakeClient({70: [GONE]}))
    assert result.replaced == 1
    p = env.publication(pub)
    assert p.replaced_by_offer_id == 7900 and p.offer_state == "deleted" and p.replaced_at is not None
    assert env.published == [900] and env.deleted == [1001]
    assert any("опубліковано #7900" in note for note in env.notes)
    # Replaced copies leave the watch list.
    assert env.run(FakeClient()).checked == 0


@pytest.mark.parametrize("kwargs", [{"auto_copy_enabled": False}, {"in_queue": False}])
def test_replace_works_without_auto_copy_or_its_queue(env, kwargs):
    env.setup(**kwargs)
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1)
    env.make_due(pub)
    assert env.run(FakeClient({70: [GONE]})).replaced == 1
    assert env.published == [900] and env.deleted == [1001]


def test_notify_mode_only_notifies_once_and_never_deletes(env):
    env.setup(mode="notify")
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1, original_state="suspect")
    env.make_due(pub)
    env.run(FakeClient({70: [GONE]}))
    assert env.deleted == [] and env.published == [] and env.publication(pub).original_state == "gone"
    assert len(env.notes) == 1 and "потребує уваги" in env.notes[0]
    env.make_due(pub)
    env.run(FakeClient({70: [GONE]}))
    assert len(env.notes) == 1 and env.deleted == []  # no repeated alerts


def test_without_candidates_nothing_is_deleted(env):
    env.setup()
    env.pool = []
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1)
    env.make_due(pub)
    result = env.run(FakeClient({70: [GONE]}))
    assert env.deleted == [] and env.published == []
    assert any("немає нових лотів" in note for note in result.notes)
    assert env.publication(pub).replaced_at is None


def test_candidate_lookup_failure_does_not_delete(env):
    env.setup()
    env.pool = MarketError("нічого не підходить", 404)
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1)
    env.make_due(pub)
    env.run(FakeClient({70: [GONE]}))
    assert env.deleted == [] and env.published == []


def test_unsuitable_candidate_is_skipped_for_the_next_one(env):
    from app.core.errors import ServiceError

    env.setup()
    env.pool = [MarketOffer(offer_id=900, url=""), MarketOffer(offer_id=901, url="")]
    env.copy_errors[900] = ServiceError("Не вдалося зіставити параметр", 422)
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1)
    env.make_due(pub)
    assert env.run(FakeClient({70: [GONE]})).replaced == 1
    assert env.published == [901] and env.publication(pub).replaced_by_offer_id == 7901


def test_paced_or_failed_copy_keeps_old_lot_and_retries_later(env):
    from app.core.errors import ServiceError

    env.setup()
    env.copy_errors[900] = ServiceError("Антиспам-пауза: наступну публікацію можна зробити через 40 с.", 429)
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1)
    env.make_due(pub)
    result = env.run(FakeClient({70: [GONE]}))
    assert result.replaced == 0 and env.deleted == []
    p = env.publication(pub)
    assert p.replaced_by_offer_id is None and p.offer_state == "active"
    assert any("відкладено" in note for note in result.notes)

    del env.copy_errors[900]  # the pause is over
    env.make_due(pub)
    assert env.run(FakeClient({70: [GONE]})).replaced == 1
    assert env.deleted == [1001]


def test_delete_failure_never_publishes_a_second_replacement(env):
    env.setup()
    env.delete_error = PermanentPublishError("FunPay відмовив")
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1)
    env.make_due(pub)
    result = env.run(FakeClient({70: [GONE]}))
    assert result.replaced == 0 and any("не видалив старий" in note for note in result.notes)
    p = env.publication(pub)
    assert p.replaced_by_offer_id == 7900 and p.replaced_at is None and p.offer_state == "active"

    env.delete_error = None
    env.make_due(pub)
    assert env.run(FakeClient({70: [GONE]})).replaced == 1
    assert env.published == [900]  # still one replacement
    assert env.deleted == [1001]


def test_unverified_replacement_keeps_old_lot(env, monkeypatch):
    env.setup()
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"],
                       original_gone_checks=1, original_state="suspect")
    monkeypatch.setattr(ow, "_replacement_is_available", lambda *args: False)
    env.make_due(pub)

    result = env.run(FakeClient({70: [GONE]}))

    stored = env.publication(pub)
    assert result.replaced == 0
    assert stored.replaced_by_offer_id == 7900
    assert stored.replaced_at is None
    assert env.deleted == []


def test_replacement_must_be_active_before_old_offer_is_deleted():
    own = SimpleNamespace(offer_id=9001, is_active=True)
    client = SimpleNamespace(get_own_offers=lambda node_id: [own])
    assert ow._replacement_is_available(client, 3486, 9001)
    own.is_active = False
    assert not ow._replacement_is_available(client, 3486, 9001)


def test_funpay_errors_never_count_as_gone(env):
    env.setup()
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1, original_state="suspect")
    env.make_due(pub)
    result = env.run(FakeClient({70: [(502, "bad gateway")]}))
    assert result.unknown == 1 and env.deleted == []
    p = env.publication(pub)
    assert p.original_gone_checks == 1 and p.original_state == "suspect"


def test_original_coming_back_resets_suspicion(env):
    env.setup()
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1, original_state="suspect")
    env.make_due(pub)
    env.run(FakeClient({70: [ALIVE]}))
    p = env.publication(pub)
    assert p.original_state == "alive" and p.original_gone_checks == 0


def test_mass_disappearance_is_treated_as_funpay_failure(env, caplog):
    env.setup()
    ids = []
    with env.factory() as db:
        for i in range(5):
            ids.append(add_copy(db, 70 + i, 1001 + i, env.catalog["active"], original_gone_checks=1))
    for pub in ids:
        env.make_due(pub)
    result = env.run(FakeClient({70 + i: [GONE] for i in range(5)}))
    assert result.anomaly and result.replaced == 0 and result.gone == 0
    assert result.anomaly_gone == result.checked == 5
    assert env.deleted == []
    assert all(env.publication(pub).original_state != "gone" for pub in ids)
    assert any("збій FunPay" in note for note in env.notes)

    _log_result(result)
    message = next(record.getMessage() for record in caplog.records
                   if "Original listing monitoring: checked" in record.getMessage())
    assert "possible FunPay outage: 5 of 5 original listings appeared unavailable" in message
    assert "no state was changed" in message
    assert not re.search(r"[А-Яа-яІіЇїЄєҐґ]", message)


def test_rate_limit_stops_the_pass(env, monkeypatch):
    # Exercise deterministic sequential order: the production path allows
    # bounded parallel reads, so requests already in flight may finish.
    monkeypatch.setattr(ow.settings, "ORIGINAL_WATCH_MAX_CONCURRENCY", 1)
    env.setup()
    with env.factory() as db:
        for i in range(3):
            add_copy(db, 70 + i, 1001 + i, env.catalog["active"])
    client = FakeClient({70: [ALIVE], 71: [(429, "slow down")], 72: [ALIVE]})
    result = env.run(client)
    assert result.rate_limited and client.probed == [70, 71]


def test_probe_pool_is_bounded_and_parallel(env, monkeypatch):
    import threading
    import time

    active = 0
    maximum_active = 0
    lock = threading.Lock()

    class Pacer:
        def wait_turn(self, sleep):
            return None

        def record_success(self):
            return None

        def record_rate_limit(self):
            return None

    monkeypatch.setattr(ow, "_probe_pacer", Pacer())

    class ConcurrentClient:
        def probe_offer(self, offer_id):
            nonlocal active, maximum_active
            with lock:
                active += 1
                maximum_active = max(maximum_active, active)
            time.sleep(0.02)
            with lock:
                active -= 1
            return ALIVE

    items = [
        (SimpleNamespace(id=index), SimpleNamespace(source_offer_id=index))
        for index in range(8)
    ]
    outcomes, rate_limited = ow._classify_due_items(
        ConcurrentClient(), items, concurrency=3, sleep=lambda _delay: None
    )

    assert len(outcomes) == 8 and not rate_limited
    assert 1 < maximum_active <= 3


def test_adaptive_pacer_ramps_and_cools_down():
    pacer = ow._AdaptiveProbePacer()
    initial_interval = pacer._interval
    for _ in range(50):
        pacer.record_success()
    assert pacer._interval < initial_interval

    after_success_interval = pacer._interval
    pacer.record_rate_limit()
    assert pacer._interval == min(pacer._maximum_interval, after_success_interval * 2)
    with pytest.raises(ow.RateLimited):
        pacer.wait_turn(lambda _delay: None)


def test_replacements_per_pass_are_capped(env):
    env.setup()
    ids = []
    with env.factory() as db:
        for i in range(4):
            ids.append(add_copy(db, 70 + i, 1001 + i, env.catalog["active"], original_gone_checks=1))
    for pub in ids:
        env.make_due(pub)
    # Only some originals vanish (below the mass-failure threshold).
    script = {70: [GONE], 71: [GONE], 72: [GONE], 73: [ALIVE]}
    result = env.run(FakeClient(script))
    assert result.replaced == ow.MAX_REPLACEMENTS_PER_PASS == len(env.deleted) == len(env.published)


def test_own_lots_and_manual_deleted_copies_are_not_watched(env):
    env.setup()
    with env.factory() as db:
        add_copy(db, 70, 1001, env.catalog["active"])
        own = add_copy(db, 71, 1002, env.catalog["active"])
        draft = db.scalars(select(ListingDraft).where(ListingDraft.source_offer_id == 71)).one()
        draft.source_kind = "own"
        deleted = add_copy(db, 72, 1003, env.catalog["active"])
        db.get(Publication, deleted).offer_state = "deleted"
        db.commit()
    client = FakeClient()
    env.run(client)
    assert client.probed == [70]


def test_another_pass_in_progress_is_refused(env):
    env.setup()
    ow._pass_lock.acquire()
    try:
        assert env.run(FakeClient()).notes == ["перевірка вже виконується"]
    finally:
        ow._pass_lock.release()


# --- API -------------------------------------------------------------------

def test_api_mode_status_and_run(client, api_session_factory, catalog, monkeypatch):
    from app.api import original_watch as api
    import contextlib

    status = client.get("/api/original-watch").json()
    assert status["mode"] == "off" and status["counts"]["watched"] == 0

    assert client.put("/api/original-watch/mode", json={"mode": "replace"}).json()["mode"] == "replace"
    assert client.put("/api/original-watch/mode", json={"mode": "delete-all"}).status_code == 422

    with api_session_factory() as db:
        add_copy(db, 70, 1001, catalog["active"])
    monkeypatch.setattr(api, "funpay_client", lambda: contextlib.nullcontext(FakeClient({70: [ALIVE]})))
    result = client.post("/api/original-watch/run").json()
    assert result["checked"] == 1 and result["alive"] == 1
    counts = client.get("/api/original-watch").json()["counts"]
    assert counts["watched"] == 1 and counts["alive"] == 1


def test_replacement_candidates_use_category_criteria_or_market_filter(api_session_factory, catalog, monkeypatch):
    seen = {}

    def fake_copy_candidates(db, client, category_id, filters, sort="strongest"):
        seen["filters"], seen["sort"] = filters, sort
        return [MarketOffer(offer_id=i, url="", seller_id=s) for i, s in ((1, "5"), (2, "999"), (3, "6"), (4, "7"))]

    monkeypatch.setattr(ow, "copy_candidates", fake_copy_candidates)
    monkeypatch.setattr(auto_copy, "_own_user_id", "999")
    client = SimpleNamespace()
    with api_session_factory() as db:
        db.add(AppSettings(id=1, market_filters={"min_rating": 4}))
        add_copy(db, 3, 5003, catalog["active"])  # offer 3 is already copied
        db.commit()
        # Not in the auto-copy queue: the market page filter is used.
        pool = ow._replacement_candidates(db, client, catalog["active"])
        assert [o.offer_id for o in pool] == [1, 4]  # 2 is our own, 3 already copied
        assert seen["filters"].min_rating == 4 and seen["sort"] == "strongest"

        db.add(AutoCopyCategory(category_id=catalog["active"], filters={"min_reviews": 50},
                                sort_by="cheapest", skipped_offer_ids=[4]))
        db.commit()
        pool = ow._replacement_candidates(db, client, catalog["active"])
        assert [o.offer_id for o in pool] == [1]  # 4 was skipped by auto-copy
        assert seen["filters"].min_reviews == 50 and seen["sort"] == "cheapest"


def test_failed_replacement_reason_is_kept_until_it_succeeds(env):
    from app.core.errors import ServiceError

    env.setup()
    env.copy_errors[900] = ServiceError("Антиспам-пауза: наступну публікацію можна зробити через 40 с.", 429)
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1)
    env.make_due(pub)
    env.run(FakeClient({70: [GONE]}))
    p = env.publication(pub)
    assert "відкладено" in p.replacement_note and p.replacement_note_at is not None

    del env.copy_errors[900]
    env.make_due(pub)
    assert env.run(FakeClient({70: [GONE]})).replaced == 1
    p = env.publication(pub)
    assert p.replacement_note is None and p.replacement_note_at is None


def test_refused_candidates_name_the_funpay_reason_in_later_passes(env):
    from app.core.errors import ServiceError

    env.setup()
    env.pool = [MarketOffer(offer_id=900, url="")]
    env.copy_errors[900] = ServiceError("Не вдалося прочитати кількість товару", 422)
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1)
    env.make_due(pub)
    env.run(FakeClient({70: [GONE]}))
    note = env.publication(pub).replacement_note
    assert "#900" in note and "кількість товару" in note

    # The refused offer is no longer offered; the stored reason still says why.
    env.pool = []
    env.make_due(pub)
    env.run(FakeClient({70: [GONE]}))
    note = env.publication(pub).replacement_note
    assert "не лишилося" in note and "#900" in note
    assert env.deleted == [] and env.published == []


def test_api_shows_why_a_copy_was_not_replaced(client, api_session_factory, catalog):
    with api_session_factory() as db:
        add_copy(db, 70, 1001, catalog["active"], original_state="gone",
                 replacement_note="у категорії немає нових лотів конкурентів для заміни")
    gone = client.get("/api/original-watch").json()["gone"]
    assert gone[0]["replacement_note"] == "у категорії немає нових лотів конкурентів для заміни"


def test_notifications_can_be_switched_off_but_are_on_by_default(env, client):
    env.setup()
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1, original_state="suspect")
    status = client.get("/api/original-watch").json()
    assert status["notify_original_gone"] is True and status["notify_replaced"] is True

    env.make_due(pub)
    env.run(FakeClient({70: [GONE]}))
    assert any("зник" in n for n in env.notes) and any("Замінено" in n for n in env.notes)

    saved = client.put("/api/original-watch/notifications",
                       json={"notify_original_gone": False, "notify_replaced": False}).json()
    assert saved["notify_original_gone"] is False and saved["notify_replaced"] is False

    env.notes.clear()
    with env.factory() as db:
        other = add_copy(db, 71, 1002, env.catalog["active"], original_gone_checks=1, original_state="suspect")
    env.make_due(other)
    result = env.run(FakeClient({71: [GONE]}))
    assert result.replaced == 1 and env.notes == []  # still replaced, just silent


def gone_copy(env):
    with env.factory() as db:
        pub = add_copy(db, 70, 1001, env.catalog["active"], original_gone_checks=1, original_state="suspect")
    env.make_due(pub)
    return pub


def test_delete_first_deletes_the_old_lot_before_publishing(env):
    env.setup(delete_first=True)
    pub = gone_copy(env)
    assert env.run(FakeClient({70: [GONE]})).replaced == 1
    assert env.events == [("delete", 1001), ("publish", 900)]
    stored = env.publication(pub)
    assert stored.replaced_by_offer_id == 7900 and stored.replaced_at is not None
    assert stored.offer_state == "deleted" and stored.replacement_pending is False


def test_delete_first_works_when_a_full_category_hides_the_new_lot_form(env, monkeypatch):
    """The form of a new lot is missing until a slot is freed: delete, then publish."""
    from app.services.funpay_publisher import PermanentPublishError

    def candidates(db, client, category_id):
        if not env.deleted:
            raise PermanentPublishError("На сторінці FunPay немає форми лота. FunPay пише: «Досягнуто ліміт лотів»")
        return [MarketOffer(offer_id=900, url="")]

    monkeypatch.setattr(ow, "_replacement_candidates", candidates)
    env.setup(delete_first=True)
    pub = gone_copy(env)
    assert env.run(FakeClient({70: [GONE]})).replaced == 1
    assert env.events == [("delete", 1001), ("publish", 900)]
    assert env.publication(pub).replaced_at is not None


def test_delete_first_deletes_nothing_when_candidates_cannot_be_read_for_another_reason(env, monkeypatch):
    from app.services.funpay_publisher import TransientPublishError

    def candidates(db, client, category_id):
        raise TransientPublishError("FunPay відповів HTTP 429.")

    monkeypatch.setattr(ow, "_replacement_candidates", candidates)
    env.setup(delete_first=True)
    pub = gone_copy(env)
    result = env.run(FakeClient({70: [GONE]}))
    assert env.events == [] and result.replaced == 0
    assert env.publication(pub).offer_state == "active"


def test_delete_first_deletes_nothing_when_there_is_nothing_to_copy(env):
    env.setup(delete_first=True)
    env.pool = []
    pub = gone_copy(env)
    env.run(FakeClient({70: [GONE]}))
    assert env.events == [] and env.publication(pub).offer_state == "active"


def test_delete_first_keeps_retrying_the_publication_after_the_deletion(env):
    from app.core.errors import ServiceError

    env.setup(delete_first=True)
    env.copy_errors[900] = ServiceError("Антиспам-пауза: наступну публікацію можна зробити через 40 с.", 429)
    pub = gone_copy(env)
    result = env.run(FakeClient({70: [GONE]}))
    stored = env.publication(pub)
    assert result.replaced == 0 and env.events == [("delete", 1001)]
    assert stored.offer_state == "deleted" and stored.replacement_pending is True and stored.replaced_at is None
    assert "відкладено" in stored.replacement_note

    # The old lot is gone from the watch list, but the replacement is still owed.
    assert env.run(FakeClient()).checked == 0
    del env.copy_errors[900]
    env.make_due(pub)
    assert env.run(FakeClient()).replaced == 1
    stored = env.publication(pub)
    assert env.events == [("delete", 1001), ("publish", 900)]
    assert stored.replacement_pending is False and stored.replaced_at is not None
    assert stored.replaced_by_offer_id == 7900 and stored.replacement_note is None


def test_default_order_is_still_publish_first(env):
    env.setup()
    gone_copy(env)
    env.run(FakeClient({70: [GONE]}))
    assert env.events == [("publish", 900), ("delete", 1001)]


def test_replace_order_setting_and_pending_list_in_the_api(client, api_session_factory, catalog):
    status = client.get("/api/original-watch").json()
    assert status["replace_delete_first"] is False and status["pending"] == []
    assert client.put("/api/original-watch/replace-order", json={"delete_first": True}).json()["replace_delete_first"] is True

    with api_session_factory() as db:
        pub_id = add_copy(db, 70, 1001, catalog["active"], replacement_pending=True)
        db.get(Publication, pub_id).offer_state = "deleted"
        db.commit()
    status = client.get("/api/original-watch").json()
    assert len(status["pending"]) == 1 and status["counts"]["pending"] == 1
