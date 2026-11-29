from datetime import date
from decimal import Decimal

import pytest

from app.api import deps
from app.db.models import FunPayOrder, Publication
from app.integrations.funpay.account import (
    parse_balances,
    parse_funpay_date,
    parse_profile,
    parse_sales,
)
from app.integrations.funpay.client import FunPayAccountInfo
from app.integrations.funpay.offers import OwnOffer
from app.services import account as account_service
from app.services.account import check_offers, sales_summary, sync_orders
from tests.conftest import create_draft

TODAY = date(2026, 11, 4)

# Copied from https://funpay.com/account/balance of the real account.
BALANCE = (
    '<h1>Фінанси<span class="balances-list"><span class="balances-delimiter">·</span>'
    '<span class="balances-value">12.50 €</span><span class="balances-delimiter">·</span>'
    '<span class="balances-value">0 ¤</span><span class="balances-delimiter">·</span>'
    '<span class="balances-value">1 234.10 $</span></span></h1>'
)

# Real profile header; the rating block follows the seller's other tool.
PROFILE = """
<div class="profile-header-cols">
  <div class="param-item"> <h5 class="text-bold">Дата реєстрації</h5>
    <div class="text-nowrap"> 22 жовтня, 18:28<br> 2 тижні тому </div> </div>
  <div class="param-item"> <h5>Рейтинг продавця</h5>
    <div class="rating-value">4.9 з 5 <span>1 024 відгуки</span></div> </div>
</div>
"""


def sale_row(order_id, status_class, title, category, buyer, price, when):
    return f"""
<a href="https://funpay.com/orders/{order_id}/" class="tc-item {status_class}">
  <div class="tc-date"><div class="tc-date-time">{when}</div></div>
  <div class="tc-order">#{order_id}</div>
  <div class="order-desc"><div>{title}</div><div class="text-muted">{category}</div></div>
  <div class="tc-user"><div class="media-user-name">{buyer}</div></div>
  <div class="tc-price" data-s="{price}">{price} <span class="unit">€</span></div>
</a>"""


SALES = (
    sale_row("ABC123", "warning", "Акаунт 60 рівня", "Aion, Аккаунти", "buyer1", "12.5", "3 листопада, 14:10")
    + sale_row("DEF456", "success", "Ключ гри", "Steam, Ключі", "buyer2", "4", "28 жовтня, 09:00")
    + sale_row("GHI789", "success", "Ще ключ", "Steam, Ключі", "buyer3", "6", "1 грудня, 10:00")
)


def test_parse_balances():
    balances = parse_balances(BALANCE)
    assert [(b.amount, b.currency) for b in balances] == [
        (Decimal("12.50"), "€"),
        (Decimal("0"), "¤"),
        (Decimal("1234.10"), "$"),
    ]


def test_parse_dates_in_both_languages():
    assert parse_funpay_date("22 жовтня, 18:28", TODAY) == date(2026, 10, 22)
    assert parse_funpay_date("3 ноября", TODAY) == date(2026, 11, 3)
    # A date "in the future" belongs to the previous year.
    assert parse_funpay_date("1 грудня, 10:00", TODAY) == date(2025, 12, 1)
    assert parse_funpay_date("5 березня 2024", TODAY) == date(2024, 3, 5)
    assert parse_funpay_date("вчора", TODAY) is None


def test_parse_profile():
    profile = parse_profile(PROFILE, TODAY)
    assert profile.rating == Decimal("4.9")
    assert profile.reviews == 1024
    assert profile.registered == date(2026, 10, 22)

    empty = parse_profile("<p>Порожньо</p>", TODAY)
    assert empty.rating is None and empty.reviews == 0


def test_parse_sales():
    sales = parse_sales(SALES, TODAY)

    assert [sale.order_id for sale in sales] == ["ABC123", "DEF456", "GHI789"]
    first = sales[0]
    assert first.status == "paid"
    assert first.title == "Акаунт 60 рівня"
    assert first.category == "Aion, Аккаунти"
    assert first.buyer == "buyer1"
    assert first.price == Decimal("12.5")
    assert first.currency == "€"
    assert first.date == date(2026, 11, 3)
    assert sales[1].status == "closed"
    assert parse_sales("<p>Мої продажі. Порожньо.</p>") == []


def test_sync_orders_is_silent_on_first_run_then_reports_new_paid(api_session_factory):
    messages = []
    sales = parse_sales(SALES, TODAY)

    with api_session_factory() as db:
        first = sync_orders(db, sales[1:], messages.append)
        assert first.baseline is True
        assert first.new == 2
        assert messages == []

        second = sync_orders(db, sales, messages.append)
        assert second.baseline is False
        assert second.new == 1
        assert second.new_paid == 1
        assert db.get(FunPayOrder, "ABC123").status == "paid"

    assert len(messages) == 1
    assert "Нове замовлення #ABC123" in messages[0]
    assert "12.50 €" in messages[0]


def test_sales_summary():
    orders = [
        FunPayOrder(order_id="1", price=Decimal("10"), category="A", sale_date=date(2026, 11, 3)),
        FunPayOrder(order_id="2", price=Decimal("5"), category="A", sale_date=date(2026, 11, 3)),
        FunPayOrder(order_id="3", price=Decimal("7"), category="B", sale_date=date(2026, 1, 1)),
    ]

    series, window_sum, categories = sales_summary(orders, TODAY)

    assert len(series) == 14
    assert series[-1]["date"] == "2026-11-04"
    assert series[-2] == {"date": "2026-11-03", "count": 2, "sum": Decimal("15")}
    assert window_sum == Decimal("15")  # the January sale is outside the window
    assert categories[0] == {"category": "A", "count": 2, "sum": Decimal("15"), "average": Decimal("7.50")}


class FakeClient:
    def __init__(self, offers=()):
        self.offers = list(offers)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get_own_offers(self, node_id):
        return self.offers

    def get_account_info(self):
        return FunPayAccountInfo(user_id=21909547, locale="uk")

    def get_balance_page(self):
        return BALANCE

    def get_profile_page(self, user_id):
        assert user_id == 21909547
        return PROFILE

    def get_sales_page(self):
        return SALES


@pytest.fixture
def published(client, product, api_session_factory):
    draft = create_draft(client, product)
    with api_session_factory() as db:
        publication = Publication(
            draft_id=draft["id"],
            status="published",
            funpay_offer_id=81237721,
            funpay_node_id=3486,
            offer_state="active",
        )
        db.add(publication)
        db.commit()
        return publication.id


def test_check_offers_reports_disappeared_offers_once(api_session_factory, published):
    messages = []

    with api_session_factory() as db:
        assert check_offers(db, FakeClient(offers=[]), messages.append) == 1
        # Still missing on the next check: no second alert.
        assert check_offers(db, FakeClient(offers=[]), messages.append) == 0

    assert len(messages) == 1
    assert "Лот #81237721 зник" in messages[0]

    present = OwnOffer(offer_id=81237721, summary="x", amount="1", price=Decimal("3"), is_active=True)
    with api_session_factory() as db:
        assert check_offers(db, FakeClient(offers=[present]), messages.append) == 0
        assert db.get(Publication, published).offer_state == "active"


def test_overview_api(client, published, monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")
    monkeypatch.setattr(deps, "FunPayClient", lambda key: FakeClient(offers=[]))
    monkeypatch.setattr(account_service, "_cache", None)

    response = client.post("/api/overview/refresh")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["balances"][0] == {"amount": "12.50", "currency": "€"}
    assert body["profile"]["rating"] == "4.9"
    assert body["offers"]["active"] == 1
    assert body["queue"] == {"published": 1}
    assert body["sales_count"] == 3
    assert len(body["series"]) == 14
    assert body["recent"][0]["order_id"] in {"ABC123", "DEF456", "GHI789"}
    assert body["cached"] is False

    assert client.get("/api/overview").json()["cached"] is True


def test_overview_without_key(client, monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", None)
    monkeypatch.setattr(account_service, "_cache", None)
    response = client.get("/api/overview")
    assert response.status_code == 200
    assert response.json()["balances"] == []

    response = client.post("/api/overview/refresh")
    assert response.status_code == 503
    assert "Ключ FunPay" in response.json()["detail"]


def test_overview_get_does_not_refresh_or_notify(client, monkeypatch):
    from app.api import overview as overview_api

    def unexpected(*args, **kwargs):
        pytest.fail("ordinary overview GET must not refresh FunPay data")

    monkeypatch.setattr(overview_api, "build_overview", unexpected)
    monkeypatch.setattr(overview_api, "notify", unexpected)
    monkeypatch.setattr(account_service, "_cache", None)

    for path in ("/api/overview", "/api/overview?refresh=true"):
        response = client.get(path)
        assert response.status_code == 200, response.text
        assert response.json()["cached"] is True
        assert response.json()["balances"] == []
        assert response.json()["updated_at"] is None


def test_overview_refresh_post_syncs_orders_and_notifies(client, api_session_factory, monkeypatch):
    from app.api import overview as overview_api

    _use_client(monkeypatch, FakeClient())
    notifications = []
    monkeypatch.setattr(overview_api, "notify", notifications.append)
    with api_session_factory() as db:
        db.add(FunPayOrder(
            order_id="DEF456",
            status="closed",
            url="https://funpay.com/orders/DEF456/",
        ))
        db.commit()

    response = client.post("/api/overview/refresh")

    assert response.status_code == 200, response.text
    assert response.json()["cached"] is False
    assert any("Нове замовлення #ABC123" in message for message in notifications)


def test_metadata_free_request_cannot_refresh_overview(client, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api import overview as overview_api
    from app.main import app

    def unexpected(*args, **kwargs):
        pytest.fail("metadata-free POST must be rejected before refreshing")

    monkeypatch.setattr(overview_api, "build_overview", unexpected)
    no_metadata_client = TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 50000),
    )

    response = no_metadata_client.post("/api/overview/refresh")
    assert response.status_code == 403


@pytest.mark.parametrize(
    "path",
    [
        "/api/overview",
        "/api/settings/commission",
        "/api/settings/funpay/status",
        "/api/settings/market-category",
        "/api/settings/market-filters",
        "/api/settings/background",
        "/api/auto-copy",
        "/api/original-watch",
    ],
)
def test_head_does_not_dispatch_get_routes(client, path):
    response = client.head(path)
    assert response.status_code == 405


def test_background_status(client, monkeypatch):
    monkeypatch.setattr(deps.settings, "MONITOR_ENABLED", True)
    monkeypatch.setattr(deps.settings, "MONITOR_INTERVAL_MINUTES", 30)

    body = client.get("/api/settings/background").json()
    assert body["monitor"] is True
    assert body["monitor_interval_minutes"] == 30


def test_monitor_skips_cycle_calmly_on_rate_limit(monkeypatch):
    from types import SimpleNamespace
    from app.jobs import monitor
    from app.services.funpay_publisher import TransientPublishError

    class Ctx:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return SimpleNamespace()

        def __exit__(self, *args):
            return False

    def limited(*args, **kwargs):
        raise TransientPublishError("FunPay відповів HTTP 429.")

    monkeypatch.setattr(monitor, "SessionLocal", Ctx)
    monkeypatch.setattr(monitor, "FunPayClient", Ctx)
    monkeypatch.setattr(monitor.funpay_session, "ensure", lambda client, notify=None: True)
    monkeypatch.setattr(monitor, "check_offers", limited)
    monitor.run_monitor_once("key")  # no exception: logged as a warning, retried next cycle


def test_sync_offer_states_spaces_out_category_pages(api_session_factory):
    from app.db.models import ListingDraft, Publication
    from app.services.funpay_offers import sync_offer_states

    with api_session_factory() as db:
        for node in (101, 102, 103):
            draft = ListingDraft(title=f"T{node}", description="d", status="published")
            db.add(draft)
            db.flush()
            db.add(Publication(draft_id=draft.id, status="published", funpay_offer_id=node * 10,
                               funpay_node_id=node))
        db.commit()
        pauses, loaded = [], []

        class Client:
            def get_own_offers(self, node_id):
                loaded.append(node_id)
                return []

        sync_offer_states(db, Client(), pause_seconds=2.0, sleep=pauses.append)
    assert sorted(loaded) == [101, 102, 103] and pauses == [2.0, 2.0]


def _http_error(status):
    import httpx

    request = httpx.Request("GET", "https://funpay.com/")
    return httpx.HTTPStatusError("boom", request=request, response=httpx.Response(status, request=request))


class FlakyClient(FakeClient):
    """Fails the first `failures` account requests with the given HTTP status."""

    def __init__(self, status, failures, **kwargs):
        super().__init__(**kwargs)
        self.status, self.failures, self.attempts = status, failures, 0

    def get_account_info(self):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise _http_error(self.status)
        return super().get_account_info()


def _use_client(monkeypatch, fake):
    from app.api import overview as overview_api

    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")
    monkeypatch.setattr(deps, "FunPayClient", lambda key: fake)
    monkeypatch.setattr(account_service, "_cache", None)
    monkeypatch.setattr(overview_api, "RATE_LIMIT_RETRY_DELAYS", (0.0, 0.0))


def test_overview_retries_a_short_rate_limit(client, published, monkeypatch):
    fake = FlakyClient(429, failures=2, offers=[])
    _use_client(monkeypatch, fake)

    response = client.post("/api/overview/refresh")

    assert response.status_code == 200, response.text
    assert fake.attempts == 3


def test_overview_gives_up_when_the_rate_limit_lasts(client, published, monkeypatch):
    fake = FlakyClient(429, failures=99, offers=[])
    _use_client(monkeypatch, fake)

    response = client.post("/api/overview/refresh")

    assert response.status_code == 502 and "429" in response.json()["detail"]
    assert fake.attempts == 3  # first try + two retries


def test_overview_does_not_retry_other_errors(client, published, monkeypatch):
    fake = FlakyClient(500, failures=99, offers=[])
    _use_client(monkeypatch, fake)

    assert client.post("/api/overview/refresh").status_code == 502
    assert fake.attempts == 1
