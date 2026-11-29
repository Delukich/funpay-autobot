import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.errors import ServiceError
from app.db.models import (
    AppSettings,
    AutoCopyCategory,
    FunPayCategory,
    ListingDraft,
    Publication,
)
from app.integrations.funpay.market import MarketOffer
from app.services import auto_copy, publish_pacing
from app.services.competitor_copy import AIGenerationError
from app.services.funpay_publisher import UNCERTAIN_PUBLISH_MARKER
from app.services.market import MarketError


def offer(offer_id, seller_id="111"):
    return MarketOffer(offer_id=offer_id, url="", title=f"Offer {offer_id}",
                       price=Decimal("1"), seller_id=seller_id)


class Client:
    def get_account_info(self):
        return SimpleNamespace(user_id=999, authenticated=True)


@pytest.fixture
def env(api_session_factory, catalog, monkeypatch):
    """Two auto-copy categories (A then B), auto-copy on, pacing free."""
    monkeypatch.setattr(auto_copy, "_own_user_id", None)
    auto_copy.reset_state()
    monkeypatch.setattr(publish_pacing.settings, "PUBLISH_DAILY_LIMIT", 0)
    with api_session_factory() as db:
        db.add(AppSettings(id=1, auto_copy_enabled=True))
        db.add_all([
            AutoCopyCategory(category_id=catalog["active"], position=1),
            AutoCopyCategory(category_id=catalog["inactive"], position=2),
        ])
        db.commit()

    candidates = {catalog["active"]: [offer(1), offer(2), offer(3)],
                  catalog["inactive"]: [offer(10), offer(11)]}
    calls = []
    behaviour = {}

    def fake_candidates(db, client, category_id, filters, use_cache=True, sort="strongest"):
        result = candidates[category_id]
        if isinstance(result, Exception):
            raise result
        return result

    def fake_copy(db, client, category_id, offer_id):
        calls.append((category_id, offer_id))
        outcome = behaviour.get(offer_id)
        if isinstance(outcome, tuple):  # (error, reached FunPay save?)
            error, saved = outcome
            if saved:
                publish_pacing.record_save()
            raise error
        publish_pacing.record_save()
        draft = ListingDraft(title="t", description="d", source_offer_id=offer_id,
                             funpay_subcategory_id=category_id, status="ready")
        db.add(draft)
        db.flush()
        db.add(Publication(draft_id=draft.id, status="published", funpay_offer_id=5000 + offer_id,
                           published_at=datetime.now(timezone.utc) - timedelta(hours=1)))
        db.commit()
        return {"offer_id": 5000 + offer_id}

    monkeypatch.setattr(auto_copy, "copy_candidates", fake_candidates)
    monkeypatch.setattr(auto_copy, "copy_and_publish_source_offer", fake_copy)
    # Pacing is tested separately; here every tick may publish.
    monkeypatch.setattr(auto_copy.publish_pacing, "blocking_reason", lambda db: None)

    def tick():
        with api_session_factory() as db:
            return auto_copy.run_auto_copy_once(db, Client())

    def entry(category_id):
        with api_session_factory() as db:
            return db.scalars(select(AutoCopyCategory).where(
                AutoCopyCategory.category_id == category_id)).one()

    return SimpleNamespace(tick=tick, entry=entry, calls=calls, behaviour=behaviour,
                           candidates=candidates, catalog=catalog, factory=api_session_factory)


def test_disabled_does_nothing(env):
    with env.factory() as db:
        db.get(AppSettings, 1).auto_copy_enabled = False
        db.commit()
    assert env.tick() == "disabled"
    assert env.calls == []


def test_waits_for_pacing(env, monkeypatch):
    monkeypatch.setattr(auto_copy.publish_pacing, "blocking_reason", lambda db: "Антиспам-пауза")
    assert env.tick().startswith("waiting")
    assert env.calls == []


def test_publishes_one_offer_per_tick_skipping_own_and_copied(env):
    a = env.catalog["active"]
    env.candidates[a] = [offer(1, seller_id="999"), offer(2), offer(3)]  # 1 is our own
    assert env.tick() == "published #5002"
    assert env.tick() == "published #5003"
    assert env.calls == [(a, 2), (a, 3)]


def test_target_reached_moves_to_next_category(env):
    a, b = env.catalog["active"], env.catalog["inactive"]
    with env.factory() as db:
        db.scalars(select(AutoCopyCategory).where(AutoCopyCategory.category_id == a)).one().target_count = 1
        db.commit()
    env.tick()
    assert env.entry(a).status == "done"
    env.tick()
    assert env.calls == [(a, 1), (b, 10)]


def test_exhausted_category_moves_on(env):
    a, b = env.catalog["active"], env.catalog["inactive"]
    env.candidates[a] = MarketError("Жоден лот не підходить", 404)
    assert env.tick() == "published #5010"
    assert env.entry(a).status == "exhausted"
    assert env.calls == [(b, 10)]


def test_unsuitable_offer_is_skipped_and_next_tried_same_tick(env):
    a = env.catalog["active"]
    env.behaviour[1] = (ServiceError("Не вдалося зіставити параметр", 422), False)
    assert env.tick() == "published #5002"
    entry = env.entry(a)
    assert entry.skipped_offer_ids == [1] and entry.status == "active"
    assert entry.save_failures == 0


def test_limit_keyword_from_funpay_finishes_category(env):
    a, b = env.catalog["active"], env.catalog["inactive"]
    env.behaviour[1] = (ServiceError("Достигнут лимит лотов в этой категории", 502), True)
    env.tick()
    assert env.entry(a).status == "limit"
    assert env.tick() == "published #5010"
    assert env.calls == [(a, 1), (b, 10)]


def test_two_refused_saves_in_a_row_count_as_limit(env):
    a = env.catalog["active"]
    env.behaviour[1] = (ServiceError("Ошибка сохранения", 502), True)
    env.behaviour[2] = (ServiceError("Ошибка сохранения", 502), True)
    env.tick()
    assert env.entry(a).status == "active" and env.entry(a).save_failures == 1
    env.tick()
    assert env.entry(a).status == "limit"
    assert "ймовірно, ліміт" in env.entry(a).last_error


def test_successful_save_resets_refusal_counter(env):
    a = env.catalog["active"]
    env.behaviour[1] = (ServiceError("Ошибка сохранения", 502), True)
    env.tick()
    env.tick()  # offer 2 succeeds
    assert env.entry(a).save_failures == 0 and env.entry(a).status == "active"


def test_ai_outage_backs_off_category(env):
    a, b = env.catalog["active"], env.catalog["inactive"]
    env.behaviour[1] = (AIGenerationError("всі провайдери недоступні", 502), False)
    env.tick()
    assert env.entry(a).next_try_at is not None
    # While A waits, B is used.
    assert env.tick() == "published #5010"


def test_uncertain_result_pauses_category(env):
    a = env.catalog["active"]
    env.behaviour[1] = (ServiceError(f"{UNCERTAIN_PUBLISH_MARKER} перевір FunPay", 502), True)
    env.tick()
    assert env.entry(a).status == "error"


def test_limit_message_detection():
    assert auto_copy.is_limit_message("Вы достигли лимита лотов")
    assert auto_copy.is_limit_message("Maximum number of offers exceeded")
    assert not auto_copy.is_limit_message("Заповніть усі поля.")


# --- API -----------------------------------------------------------------

def test_api_manage_categories(client, catalog):
    state = client.get("/api/auto-copy").json()
    assert state["enabled"] is False and state["categories"] == []

    state = client.post("/api/auto-copy/categories",
                        json={"category_id": catalog["active"], "target_count": 5}).json()
    state = client.post("/api/auto-copy/categories",
                        json={"category_id": catalog["inactive"]}).json()
    assert [c["category"]["id"] for c in state["categories"]] == [catalog["active"], catalog["inactive"]]
    assert state["categories"][0]["target_count"] == 5
    assert state["categories"][1]["target_count"] is None
    assert client.post("/api/auto-copy/categories",
                       json={"category_id": catalog["active"]}).status_code == 409
    assert client.post("/api/auto-copy/categories",
                       json={"category_id": catalog["game"]}).status_code == 422

    second = state["categories"][1]["id"]
    state = client.patch(f"/api/auto-copy/categories/{second}", json={"move": -1}).json()
    assert state["categories"][0]["id"] == second
    state = client.patch(f"/api/auto-copy/categories/{second}",
                         json={"target_count": 3, "enabled": False}).json()
    assert state["categories"][0]["target_count"] == 3 and state["categories"][0]["enabled"] is False
    state = client.patch(f"/api/auto-copy/categories/{second}", json={"target_count": None}).json()
    assert state["categories"][0]["target_count"] is None

    assert client.put("/api/auto-copy/enabled", json={"enabled": True}).json()["enabled"] is True
    state = client.delete(f"/api/auto-copy/categories/{second}").json()
    assert len(state["categories"]) == 1


def test_api_delete_categories_sequentially_after_refresh_and_patch(
    client, catalog, api_session_factory
):
    with api_session_factory() as db:
        extras = [
            FunPayCategory(
                kind="lots",
                funpay_id=9000 + index,
                name=f"Extra category {index}",
                parent_id=catalog["game"],
            )
            for index in range(2)
        ]
        db.add_all(extras)
        db.flush()
        extra_ids = [item.id for item in extras]
        db.commit()

    category_ids = [catalog["active"], catalog["inactive"], *extra_ids]
    for category_id in category_ids:
        response = client.post("/api/auto-copy/categories", json={"category_id": category_id})
        assert response.status_code == 201, response.text

    refreshed = client.get("/api/auto-copy").json()
    entry_ids = {item["category"]["id"]: item["id"] for item in refreshed["categories"]}
    patched = client.patch(
        f"/api/auto-copy/categories/{entry_ids[category_ids[1]]}",
        json={"target_count": 4},
    )
    assert patched.status_code == 200

    refreshed = client.get("/api/auto-copy").json()
    entry_ids = {item["category"]["id"]: item["id"] for item in refreshed["categories"]}
    remaining = category_ids.copy()
    first_entry_id = entry_ids[category_ids[0]]
    for index, category_id in enumerate(category_ids):
        response = client.delete(f"/api/auto-copy/categories/{entry_ids[category_id]}")
        assert response.status_code == 200, response.text
        remaining.remove(category_id)
        assert [item["category"]["id"] for item in response.json()["categories"]] == remaining

        if index == 0:
            assert client.delete(f"/api/auto-copy/categories/{first_entry_id}").status_code == 404

    assert client.get("/api/auto-copy").json()["categories"] == []


def test_api_restart_resumes_finished_category(client, catalog, api_session_factory):
    entry = client.post("/api/auto-copy/categories",
                        json={"category_id": catalog["active"]}).json()["categories"][0]
    with api_session_factory() as db:
        item = db.get(AutoCopyCategory, entry["id"])
        item.status, item.skipped_offer_ids, item.save_failures = "limit", [1, 2], 2
        db.commit()
    state = client.patch(f"/api/auto-copy/categories/{entry['id']}", json={"restart": True}).json()
    row = state["categories"][0]
    assert row["status"] == "active" and row["skipped_count"] == 0


def test_auto_copy_page_renders(client):
    page = client.get("/auto-copy")
    assert page.status_code == 200
    assert "Черга категорій" in page.text and "/api/auto-copy" in page.text


def test_same_skip_reason_three_times_stops_category(env, monkeypatch):
    monkeypatch.setattr(auto_copy, "CANDIDATES_PER_TICK", 2)
    a, b = env.catalog["active"], env.catalog["inactive"]
    env.candidates[a] = [offer(i) for i in range(1, 6)]
    for i in range(1, 6):
        env.behaviour[i] = (ServiceError("ID параметра «quantity» не підтверджується", 422), False)
    env.tick()  # offers 1, 2 skipped
    assert env.entry(a).status == "active"
    env.tick()  # offer 3 -> third identical reason -> stop, then B is used
    assert env.entry(a).status == "error"
    assert "3 лоти поспіль" in env.entry(a).last_error
    assert env.calls[-1] == (b, 10)
    assert (a, 4) not in env.calls


def test_several_unsuitable_offers_are_tried_in_one_tick(env):
    a = env.catalog["active"]
    env.candidates[a] = [offer(i) for i in range(1, 8)]
    env.behaviour[1] = (ServiceError("Параметр A не підходить", 422), False)
    env.behaviour[2] = (ServiceError("Параметр B не підходить", 422), False)
    env.behaviour[3] = (ServiceError("Параметр C не підходить", 422), False)
    env.tick()  # three different reasons: nothing stops, the fourth offer is copied
    assert env.entry(a).status == "active"
    assert (a, 4) in env.calls


def test_an_offer_that_keeps_failing_on_funpay_is_skipped(env, monkeypatch):
    monkeypatch.setattr(auto_copy, "FUNPAY_RETRY", timedelta(0))
    a = env.catalog["active"]
    env.candidates[a] = [offer(1), offer(2)]
    env.behaviour[1] = (ServiceError("Не вдалося перенести фото конкурента: збій", 502), False)
    env.tick()
    env.tick()
    assert env.calls.count((a, 1)) == 2 and (a, 2) not in env.calls  # still retried
    env.tick()  # third failure: offer 1 is skipped and offer 2 is copied at once
    assert (a, 2) in env.calls
    assert 1 in env.entry(a).skipped_offer_ids


def test_photo_upload_rate_limit_pauses_instead_of_skipping_the_offer(env):
    a = env.catalog["active"]
    env.behaviour[1] = (ServiceError(
        "Не вдалося перенести фото конкурента: FunPay відповів HTTP 429 на завантаження фото 1 з 2.", 502), False)
    assert "rate limit" in env.tick()
    assert 1 not in (env.entry(a).skipped_offer_ids or [])


def test_funpay_429_pauses_everything(env):
    from app.services.funpay_publisher import TransientPublishError
    env.behaviour[1] = (TransientPublishError("FunPay відповів HTTP 429."), False)
    assert "rate limit" in env.tick()
    calls = len(env.calls)
    assert env.tick().startswith("waiting: FunPay rate limit")
    assert len(env.calls) == calls  # nothing touched FunPay during the pause


def test_missing_category_required_field_skips_candidate_without_fabricating_value(env):
    category_id = env.catalog["active"]
    env.candidates[category_id] = [offer(1), offer(2)]
    env.behaviour[1] = (
        ServiceError("Заповніть усі поля. Количество матчей: Заповніть це поле.", 422),
        True,
    )

    result = env.tick()

    assert result == f"category {category_id}: offer rejected by FunPay"
    assert env.calls == [(category_id, 1)]
    assert 1 in (env.entry(category_id).skipped_offer_ids or [])
    assert env.tick() == "published #5002"
    assert env.calls == [(category_id, 1), (category_id, 2)]


def test_last_run_is_kept_after_failed_attempt(env):
    env.behaviour[1] = (AIGenerationError("AI down", 502), False)
    env.tick()
    assert env.entry(env.catalog["active"]).last_run_at is not None


def test_waiting_categories_are_reported(env):
    env.behaviour[1] = env.behaviour[10] = (AIGenerationError("AI down", 502), False)
    env.tick()
    env.tick()
    assert env.tick() == "waiting: 2 category(ies) will retry later"


def test_funpay_failure_does_not_skip_the_offer(env):
    a = env.catalog["active"]
    env.behaviour[1] = (ServiceError("FunPay повернув сторінку іншого оголошення.", 502), False)
    assert "retry later" in env.tick()
    entry = env.entry(a)
    assert not entry.skipped_offer_ids and entry.next_try_at is not None
    assert entry.status == "active"


def test_cookie_consent_error_uses_english_logs_and_keeps_user_message(env, caplog):
    from app.core.i18n import has_cyrillic
    from app.integrations.funpay.offers import (
        FunPayTransientPageError,
        parse_offer_form,
    )
    from app.jobs.auto_copy import _log_outcome
    from app.services.funpay_publisher import TransientPublishError, funpay_errors

    with pytest.raises(FunPayTransientPageError) as cookie_error:
        parse_offer_form(
            "<html><body>Cookies are required for the site to work.</body></html>"
        )
    user_message = str(cookie_error.value)

    with pytest.raises(TransientPublishError) as publish_error:
        with funpay_errors():
            raise cookie_error.value
    assert publish_error.value.message == user_message
    assert publish_error.value.__cause__ is cookie_error.value

    category_id = env.catalog["active"]
    env.behaviour[1] = (cookie_error.value, False)
    with caplog.at_level(logging.WARNING, logger="app.services.auto_copy"):
        outcome = env.tick()

    service_log = next(
        record.getMessage() for record in caplog.records
        if record.name == "app.services.auto_copy"
        and "deferred after FunPay error" in record.getMessage()
    )
    assert service_log == (
        f"Auto-copy category {category_id} deferred after FunPay error on offer 1: "
        "FunPay returned a cookie consent page instead of the offer form."
    )
    assert env.entry(category_id).last_error == user_message
    assert has_cyrillic(user_message)
    assert outcome == (
        f"category {category_id}: FunPay unavailable "
        "(FunPay returned a cookie consent page instead of the offer form.)"
    )
    assert not has_cyrillic(service_log + outcome)

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.jobs.auto_copy"):
        _log_outcome(outcome)
    job_summary = next(
        record.getMessage() for record in caplog.records
        if record.name == "app.jobs.auto_copy"
    )
    assert job_summary == (
        f"Auto-copy: category {category_id}: FunPay unavailable "
        "(FunPay returned a cookie consent page instead of the offer form.)"
    )


def test_api_criteria_default_from_market_and_editable(client, catalog):
    client.put("/api/settings/market-filters", json={"min_rating": 4, "min_reviews": 50})
    row = client.post("/api/auto-copy/categories",
                      json={"category_id": catalog["active"]}).json()["categories"][0]
    # A new category follows the common criteria (the market filter until they are set).
    assert row["filters"]["min_rating"] == 4 and row["own_filters"] is False and row["own_sort"] is False
    assert row["criteria"] == "рейтинг від 4★ · відгуків від 50 · порядок: найсильніші продавці"

    row = client.patch(f"/api/auto-copy/categories/{row['id']}", json={
        "filters": {"min_price": "1.5", "max_price": "10", "online_only": True, "skip_rentals": True,
                    "seller_blocklist": "BadShop, 123"},
        "sort_by": "cheapest",
    }).json()["categories"][0]
    assert row["sort_by"] == "cheapest" and row["own_filters"] and row["own_sort"]
    assert row["criteria"] == (
        "ціна 1.5–10 · лише онлайн · без оренди · чорний список: 2 · порядок: найдешевші"
    )
    bad = client.patch(f"/api/auto-copy/categories/{row['id']}",
                       json={"filters": {"min_price": "10", "max_price": "1"}})
    assert bad.status_code == 422


def test_api_criteria_change_reopens_exhausted_category(client, catalog, api_session_factory):
    entry = client.post("/api/auto-copy/categories",
                        json={"category_id": catalog["active"]}).json()["categories"][0]
    with api_session_factory() as db:
        db.get(AutoCopyCategory, entry["id"]).status = "exhausted"
        db.commit()
    row = client.patch(f"/api/auto-copy/categories/{entry['id']}",
                       json={"filters": {"min_rating": 3}}).json()["categories"][0]
    assert row["status"] == "active"


def test_api_preview_marks_order_and_states(client, catalog, api_session_factory, monkeypatch):
    from app.api import auto_copy as api
    from app.services.market import CandidateOverview

    entry = client.post("/api/auto-copy/categories",
                        json={"category_id": catalog["active"]}).json()["categories"][0]
    with api_session_factory() as db:
        db.get(AutoCopyCategory, entry["id"]).skipped_offer_ids = [3]
        draft = ListingDraft(title="t", description="d", source_offer_id=2,
                             funpay_subcategory_id=catalog["active"], status="ready")
        db.add(draft)
        db.commit()

    ranked = [offer(1), offer(2), offer(3), offer(4, seller_id="999"), offer(5)]
    monkeypatch.setattr(api, "candidate_overview", lambda db, client, cid, filters, sort, **kwargs:
                        CandidateOverview(total=9, matched=5, excluded={"rating": 4}, ranked=ranked))
    monkeypatch.setattr(api, "own_seller_id", lambda client: "999")
    monkeypatch.setattr(api, "funpay_client", lambda: __import__("contextlib").nullcontext(Client()))

    data = client.get(f"/api/auto-copy/categories/{entry['id']}/preview").json()
    assert (data["total"], data["matched"], data["excluded"], data["queued"]) == (9, 5, {"rating": 4}, 2)
    assert [(i["offer_id"], i["state"], i["queue_number"]) for i in data["items"]] == [
        (1, "queued", 1), (2, "copied", None), (3, "skipped", None), (4, "own", None), (5, "queued", 2),
    ]



def test_rank_candidates_orders():
    from app.services.market import rank_candidates
    a = MarketOffer(offer_id=1, url="", price=Decimal("5"), seller="A", rating=5, reviews=10)
    b = MarketOffer(offer_id=2, url="", price=Decimal("1"), seller="B", rating=3, reviews=900)
    c = MarketOffer(offer_id=3, url="", price=Decimal("3"), seller="C", rating=5, reviews=500)
    assert [o.offer_id for o in rank_candidates([a, b, c], "cheapest")] == [2, 3, 1]
    assert [o.offer_id for o in rank_candidates([a, b, c], "reviews")] == [2, 3, 1]
    assert rank_candidates([a, b, c], "strongest")[0].offer_id == 3


def test_own_lot_drafts_are_not_counted_as_copies(env):
    a = env.catalog["active"]
    with env.factory() as db:
        draft = ListingDraft(title="mine", description="d", source_offer_id=1, source_kind="own",
                             funpay_subcategory_id=a, status="ready")
        db.add(draft)
        db.flush()
        db.add(Publication(draft_id=draft.id, status="published", funpay_offer_id=777))
        db.commit()
        assert auto_copy.copied_count(db, a) == 0
        assert 1 not in auto_copy.already_copied(db, a)


def test_funpay_field_rejection_skips_offer_instead_of_marking_limit(env):
    a = env.catalog["active"]
    message = "Заповніть усі поля. Подробное описание: Занадто багато рядків."
    env.behaviour[1] = (ServiceError(message, 502), True)
    env.behaviour[2] = (ServiceError(message, 502), True)
    env.tick()
    env.tick()
    entry = env.entry(a)
    assert entry.status == "active" and entry.save_failures == 0
    assert entry.skipped_offer_ids == [1, 2]


def _due_now(env, category_id):
    with env.factory() as db:
        db.scalars(select(AutoCopyCategory).where(AutoCopyCategory.category_id == category_id)).one().next_try_at = (
            datetime.now(timezone.utc) - timedelta(seconds=1))
        db.commit()


def test_a_category_stopped_by_an_uncertain_save_resumes_when_the_lot_is_found(env):
    a = env.catalog["active"]
    marker = auto_copy.UNCERTAIN_PUBLISH_MARKER
    env.candidates[a] = [offer(1), offer(2)]
    env.behaviour[1] = (ServiceError(f"{marker} FunPay підтвердив збереження, але лот поки не знайдено.", 502), True)
    env.tick()
    stopped = env.entry(a)
    assert stopped.status == "error" and marker in stopped.last_error
    assert stopped.next_try_at is not None  # it will be re-checked by itself

    # FunPay now lists the lot: the re-check finds it and the category resumes.
    _due_now(env, a)
    env.behaviour.pop(1)
    env.calls.clear()
    assert "resumed" in env.tick()
    resumed = env.entry(a)
    assert resumed.status == "active" and resumed.last_error is None
    assert env.calls == [(a, 1)]  # the same offer was only reconciled, not another one created


def test_an_uncertain_category_is_given_up_after_a_few_rechecks(env):
    a = env.catalog["active"]
    marker = auto_copy.UNCERTAIN_PUBLISH_MARKER
    env.candidates[a] = [offer(1)]
    env.behaviour[1] = (ServiceError(f"{marker} лот поки не знайдено.", 502), True)
    env.tick()
    for _ in range(auto_copy.UNCERTAIN_RECHECKS + 2):
        _due_now(env, a)
        env.tick()
    assert env.entry(a).status == "error"  # a human decides now
    assert auto_copy._uncertain_checks[a] == auto_copy.UNCERTAIN_RECHECKS


def test_photo_quota_pauses_the_category_instead_of_skipping_the_offer(env):
    from app.services.competitor_copy import PhotoQuotaPause

    a = env.catalog["active"]
    env.candidates[a] = [offer(1), offer(2)]
    env.behaviour[1] = (PhotoQuotaPause("FunPay тимчасово не приймає нові фото."), False)
    assert "photo upload quota" in env.tick()
    entry = env.entry(a)
    assert 1 not in (entry.skipped_offer_ids or []) and entry.next_try_at is not None
