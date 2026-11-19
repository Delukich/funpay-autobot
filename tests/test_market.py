from decimal import Decimal

import pytest

from app.api import deps, market as market_api
from app.core.errors import ServiceError
from app.db.models import Product
from app.integrations.funpay.market import parse_category_page
from app.integrations.funpay.offers import parse_offer_form
from app.services import market as market_service
from app.services.market import (
    analyze_category,
    comparable_offers,
    offer_score,
    price_stats,
    suggest_listing,
)
from tests.test_funpay_offers import FORM_44


def offer_row(offer_id, title, price, seller=None, rating=5, reviews=10,
              online=True, auto=False, promoted=False, rental=False, **params):
    seller = seller or f"Seller{offer_id}"
    if rental:
        params["type"] = "аренда"
    attrs = "".join(f' data-f-{key}="{value}"' for key, value in params.items())
    return f"""
<a href="https://funpay.com/uk/lots/offer?id={offer_id}" class="tc-item{' offer-promo offer-promoted' if promoted else ''}"
   {'data-online="1"' if online else ''} {'data-auto="1"' if auto else ''} data-server="194" data-side="11"{attrs}>
  <div class="tc-server hidden-xs">(DE) Odin</div>
  <div class="tc-side hidden-xs">Асмодиане (Asmodians)</div>
  <div class="tc-desc"><div class="tc-desc-text">{title}</div></div>
  <div class="tc-user"><div class="media media-user online style-circle"><div class="media-body">
    <div class="media-user-name"> <span class="pseudo-a" data-href="https://funpay.com/uk/users/{9000 + offer_id}/">{seller}</span> </div>
    <div class="media-user-reviews"><div class="rating-stars rating-{rating}"><i class="fas"></i></div><span class="rating-mini-count">{reviews}</span></div>
  </div></div></div>
  <div class="tc-price" data-s="{price}"><div>{price} <span class="unit">€</span></div></div>
</a>"""


# Structure copied from https://funpay.com/lots/44/ (Aion EU, NA accounts).
PAGE = (
    """
<div class="form-group lot-field" data-id="level"><label class="control-label">Уровень</label>
  <input type="hidden" class="lot-field-input range-value" name="f-level" value=""></div>
<div class="tc table-hover table-clickable">"""
    + offer_row(1, "🔥 Аккаунт 90 уровень, Заклинатель", "40.5", reviews=900, auto=True, level="90", **{"class": "%заклинатель-spiritmaster"})
    + offer_row(2, "Аккаунт 65 уровень", "20", reviews=300, level="65", **{"class": "целитель"})
    + offer_row(3, "Аккаунт 60 уровень", "18", reviews=5, online=False, rental=True, level="60", **{"class": "целитель"})
    + offer_row(4, "Аккаунт 62 уровень", "22", reviews=50, level="62", **{"class": "целитель"})
    + offer_row(5, "РЕКЛАМА", "0.5", reviews=10000, promoted=True, level="10")
    + "</div>"
)


def test_parse_category_page():
    page = parse_category_page(PAGE)

    assert [offer.offer_id for offer in page.offers] == [1, 2, 3, 4, 5]
    first = page.offers[0]
    assert first.title == "🔥 Аккаунт 90 уровень, Заклинатель"
    assert first.price == Decimal("40.5")
    assert first.currency == "€"
    assert first.seller == "Seller1"
    assert first.rating == 5
    assert first.reviews == 900
    assert first.online and first.auto_delivery and not first.promoted
    assert first.params == {
        "server": "194",
        "side": "11",
        "level": "90",
        "class": "%заклинатель-spiritmaster",
    }
    assert page.offers[4].promoted is True
    assert page.labels["level"] == "Уровень"
    assert page.value_labels["server"] == {"194": "(DE) Odin"}


def test_price_stats():
    stats = price_stats([Decimal("1"), Decimal("2"), Decimal("3"), Decimal("10")])
    assert stats.min == Decimal("1.00")
    assert stats.median == Decimal("2.50")
    assert stats.max == Decimal("10.00")
    assert price_stats([]).median is None


def test_score_prefers_experienced_online_sellers():
    page = parse_category_page(PAGE)
    scores = {offer.offer_id: offer_score(offer) for offer in page.offers[:4]}
    assert scores[1] > scores[2] > scores[4] > scores[3]


class FakeClient:
    def __init__(self):
        self.page_requests = 0

    def get_category_page(self, node_id):
        self.page_requests += 1
        return PAGE

    def get_offer_form(self, node_id):
        return parse_offer_form(FORM_44)


@pytest.fixture
def aion_category(api_session_factory):
    from app.db.models import FunPayCategory

    with api_session_factory() as db:
        game = FunPayCategory(kind="game", funpay_id=24, name="Aion", region="EU, NA")
        db.add(game)
        db.flush()
        lots = FunPayCategory(kind="lots", funpay_id=44, name="Аккаунты", parent_id=game.id)
        db.add(lots)
        db.commit()
        return lots.id


@pytest.fixture(autouse=True)
def clear_cache():
    market_service._cache.clear()


def test_analysis(api_session_factory, aion_category):
    client = FakeClient()
    with api_session_factory() as db:
        analysis = analyze_category(db, client, aion_category)
        analyze_category(db, client, aion_category)

    assert client.page_requests == 1  # cached
    assert analysis.total == 5
    assert analysis.promoted == 1
    assert analysis.regular == 4
    # Promoted offer is excluded from prices.
    assert analysis.prices.min == Decimal("18.00")
    assert analysis.top_auto_share == 0.25
    assert analysis.top_emoji_share == 0.25
    assert "аккаунт" in dict(analysis.keywords)
    # Game and category words are not useful keywords.
    assert "aion" not in dict(analysis.keywords)

    params = {usage.id: usage for usage in analysis.params}
    assert params["level"].numeric is True
    assert params["level"].form_field == "fields[level]"
    assert params["level"].label == "Рівень"  # from the offer form
    assert params["server"].numeric is False
    assert params["server"].form_field == "server_id"
    assert params["class"].options  # select options from the form


def test_suggestion_uses_own_product_and_comparable_prices(api_session_factory, aion_category):
    with api_session_factory() as db:
        analysis = analyze_category(db, FakeClient(), aion_category)

    product = Product(name="Мій акаунт Aion", description="Повний доступ, рідна пошта.")
    values = {"level": "63", "server": "194", "class": "Целитель"}

    similar = comparable_offers(analysis, {"level": "63"})
    assert {offer.offer_id for offer in similar} == {2, 3, 4}

    suggestion = suggest_listing(analysis, product, values)

    assert suggestion.title.startswith("Мій акаунт Aion | ")
    assert "63 рівень" in suggestion.title
    assert "(DE) Odin" in suggestion.title
    assert "Повний доступ, рідна пошта." in suggestion.description
    assert "Видача: вручну" in suggestion.description
    # Competitors' titles are never copied.
    assert "Заклинатель" not in suggestion.title
    assert suggestion.extra_fields == {
        "fields[level]": "63",
        "server_id": "194",
        "fields[class]": "Целитель",
    }


def test_suggestion_price_strategies(api_session_factory, aion_category):
    with api_session_factory() as db:
        analysis = analyze_category(db, FakeClient(), aion_category)

    product = Product(name="X", sale_price=Decimal("99"))
    values = {"level": "63"}  # comparable: 20, 18, 22

    assert suggest_listing(analysis, product, values).price == Decimal("20.00")
    assert suggest_listing(analysis, product, values, "competitive").price == Decimal("19.00")
    assert suggest_listing(analysis, product, values, "product").price == Decimal("99")

    lonely = suggest_listing(analysis, product, {"level": "200"})
    assert lonely.comparable is None
    assert any("замало" in note for note in lonely.notes)


def test_market_api(client, aion_category, monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")

    class Factory(FakeClient):
        def __init__(self, key):
            super().__init__()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(deps, "FunPayClient", Factory)

    analysis = client.post(f"/api/market/{aion_category}/analysis", json={})
    assert analysis.status_code == 200, analysis.text
    body = analysis.json()
    assert body["regular"] == 4
    assert "offers" not in body
    assert body["top_offers"][0]["offer_id"] == 1

    product = client.post("/api/products", json={"name": "Мій акаунт"}).json()
    suggestion = client.post(
        f"/api/market/{aion_category}/suggest",
        json={"product_id": product["id"], "params": {"level": "63"}},
    )
    assert suggestion.status_code == 200, suggestion.text
    assert suggestion.json()["price"] == "20.00"  # the market price is entered as it is
    assert "ціна з ринку" in suggestion.json()["notes"][0]
    assert suggestion.json()["comparable"]["count"] == 3


def test_market_copy_button_is_wired_to_copy_publish_api(client):
    page = client.get("/market")

    assert page.status_code == 200
    assert 'copyButton.dataset.copyPublish = ""' in page.text
    assert 'copyButton.dataset.offerId = String(offer.offer_id)' in page.text
    assert 'copyStatus.dataset.copyStatus = ""' in page.text
    assert 'event.target.closest("[data-copy-publish]")' in page.text
    assert '/api/market/${analysis.category_id}/offers/${button.dataset.offerId}/copy-publish' in page.text
    assert 'setMessage(output, error.message, "error")' in page.text
    assert 'Генеруємо тексти через AI' in page.text


def test_market_copy_publish_api_routes_and_returns_service_error(client, monkeypatch):
    calls = []
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "test-key")

    class FunPayContext:
        def __init__(self, key):
            assert key == "test-key"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(deps, "FunPayClient", FunPayContext)

    def copy_publish(db, funpay, category_id, offer_id, texts=None):
        assert isinstance(funpay, FunPayContext)
        calls.append((category_id, offer_id))
        return {
            "publication_id": 17,
            "offer_id": 80950698,
            "url": "https://funpay.com/lots/offerEdit?node=44&offer=80950698",
            "status": "published",
            "reused": False,
        }

    monkeypatch.setattr(market_api, "copy_and_publish_source_offer", copy_publish)

    result = client.post("/api/market/3486/offers/9001/copy-publish")

    assert result.status_code == 200
    assert result.json()["offer_id"] == 80950698
    assert calls == [(3486, 9001)]

    def fail_copy(*args):
        raise ServiceError("Не вдалося зіставити параметр «Сервер». ", 422)

    monkeypatch.setattr(market_api, "copy_and_publish_source_offer", fail_copy)
    failed = client.post("/api/market/3486/offers/9001/copy-publish")

    assert failed.status_code == 422
    assert failed.json() == {"detail": "Не вдалося зіставити параметр «Сервер». "}

    def fail_local_ai(*args):
        raise ServiceError(
            "Ollama не відповіла вчасно. Спробуй пізніше.",
            502,
        )

    monkeypatch.setattr(market_api, "copy_and_publish_source_offer", fail_local_ai)
    local_ai_failed = client.post("/api/market/3486/offers/9001/copy-publish")

    assert local_ai_failed.status_code == 502
    assert "Ollama не відповіла вчасно" in local_ai_failed.json()["detail"]


def test_market_category_setting(client, catalog):
    assert client.get("/api/settings/market-category").json() == {"category": None}

    saved = client.put("/api/settings/market-category", json={"category_id": catalog["active"]})
    assert saved.json()["category"]["id"] == catalog["active"]

    assert client.put(
        "/api/settings/market-category", json={"category_id": catalog["game"]}
    ).status_code == 422


def test_seller_filter_matches_and_validates():
    from app.services.market import MarketError, OfferFilter

    page = parse_category_page(PAGE)
    no_reviews = page.offers[0].__class__(offer_id=9, url="u", rating=None, reviews=0)

    assert OfferFilter(min_rating=0).matches(no_reviews) is True
    assert OfferFilter(min_rating=1).matches(no_reviews) is False

    selected = OfferFilter(min_reviews=50, max_reviews=500)
    assert [o.offer_id for o in page.offers if selected.matches(o)] == [2, 4]

    with pytest.raises(MarketError, match="рейтингу"):
        OfferFilter(min_rating=5, max_rating=3).validate()
    with pytest.raises(MarketError, match="відгуків"):
        OfferFilter(min_reviews=10, max_reviews=1).validate()


def test_analysis_with_seller_filter_uses_cached_page(api_session_factory, aion_category):
    from app.services.market import OfferFilter

    client = FakeClient()
    with api_session_factory() as db:
        full = analyze_category(db, client, aion_category)
        filtered = analyze_category(
            db, client, aion_category, filters=OfferFilter(min_reviews=50, max_reviews=500)
        )

    assert client.page_requests == 1  # the filter reuses the cached page
    assert full.matched == 5
    assert filtered.total == 5
    assert filtered.matched == 2
    assert {o.offer_id for o in filtered.top_offers} == {2, 4}
    assert filtered.prices.min == Decimal("20.00")
    assert filtered.prices.max == Decimal("22.00")

    product = Product(name="X")
    # Comparable prices also come only from the filtered sellers: 20 and 22.
    assert suggest_listing(filtered, product, {"level": "63"}).comparable is None
    assert suggest_listing(full, product, {"level": "63"}).price == Decimal("20.00")


def test_market_api_filters(client, aion_category, monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")

    class Factory(FakeClient):
        def __init__(self, key):
            super().__init__()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(deps, "FunPayClient", Factory)
    url = f"/api/market/{aion_category}/analysis"

    body = client.post(url, json={"filters": {"min_reviews": 50, "max_reviews": 500}}).json()
    assert body["matched"] == 2
    assert body["filters"]["min_reviews"] == 50
    assert body["filters"]["max_reviews"] == 500
    assert body["excluded"] == {"reviews": 3}

    assert client.post(url, json={"filters": {"min_rating": 4, "max_rating": 2}}).status_code == 422
    assert client.post(url, json={"filters": {"max_rating": 6}}).status_code == 422

    nobody = client.post(url, json={"filters": {"min_reviews": 100000}})
    assert nobody.status_code == 404
    assert "Розшир його" in nobody.json()["detail"]
    assert "кількість відгуків: 5" in nobody.json()["detail"]

    product = client.post("/api/products", json={"name": "Мій акаунт"}).json()
    suggestion = client.post(
        f"/api/market/{aion_category}/suggest",
        json={
            "product_id": product["id"],
            "params": {"level": "63"},
            "filters": {"min_reviews": 0, "max_reviews": 100},
        },
    ).json()
    # Sellers with 5 and 50 reviews → comparable prices 18 and 22 (fewer than 3).
    assert suggestion["comparable"] is None


def test_strongest_offers_are_limited_per_seller():
    from app.integrations.funpay.market import MarketOffer
    from app.services.market import MAX_PER_SELLER, strongest_offers

    shop = [MarketOffer(offer_id=i, url="u", seller="BigShop", rating=5, reviews=100000) for i in range(5)]
    small = [MarketOffer(offer_id=10 + i, url="u", seller=f"S{i}", rating=5, reviews=10) for i in range(3)]

    top = strongest_offers(shop + small, limit=4)

    assert [o.seller for o in top].count("BigShop") == MAX_PER_SELLER
    assert len(top) == 4



def test_parser_reads_seller_id_and_rental_type():
    page = parse_category_page(PAGE)
    assert page.offers[0].seller_id == "9001"
    assert page.offers[2].params["type"] == "аренда"
    assert market_service.OfferFilter(skip_rentals=True).exclusion_reason(page.offers[2]) == "rental"


def test_parse_seller_blocklist():
    from app.services.market import parse_seller_blocklist

    nicks, ids = parse_seller_blocklist(
        "# мої конкуренти\n@BigShop, 123; https://funpay.com/uk/users/456/\n  shop2  "
    )
    assert nicks == {"bigshop", "shop2"}
    assert ids == {"123", "456"}


def test_offer_filter_reasons():
    from app.services.market import OfferFilter

    offers = {offer.offer_id: offer for offer in parse_category_page(PAGE).offers}

    assert OfferFilter(seller_blocklist="seller1").exclusion_reason(offers[1]) == "blocked"
    assert OfferFilter(seller_blocklist="9002").exclusion_reason(offers[2]) == "blocked"
    assert OfferFilter(online_only=True).exclusion_reason(offers[3]) == "online"
    assert OfferFilter(auto_delivery_only=True).exclusion_reason(offers[2]) == "auto"
    assert OfferFilter(auto_delivery_only=True).exclusion_reason(offers[1]) is None
    assert OfferFilter(skip_rentals=True).exclusion_reason(offers[3]) == "rental"
    assert OfferFilter(skip_rentals=True).exclusion_reason(offers[2]) is None
    assert OfferFilter(min_price=Decimal("19")).exclusion_reason(offers[3]) == "price"
    assert OfferFilter(max_price=Decimal("21")).exclusion_reason(offers[4]) == "price"

    with pytest.raises(Exception, match="ціни"):
        OfferFilter(min_price=Decimal("5"), max_price=Decimal("1")).validate()


def test_analysis_counts_excluded_offers(api_session_factory, aion_category):
    from app.services.market import OfferFilter

    with api_session_factory() as db:
        analysis = analyze_category(
            db,
            FakeClient(),
            aion_category,
            filters=OfferFilter(skip_rentals=True, seller_blocklist="Seller4", max_price=Decimal("30")),
        )

    # #1 too expensive, #3 rental, #4 blocked; #2 and the promoted #5 remain.
    assert analysis.excluded == {"price": 1, "rental": 1, "blocked": 1}
    assert analysis.matched == 2
    assert [offer.offer_id for offer in analysis.top_offers] == [2]


def test_saved_market_filters(client):
    assert client.get("/api/settings/market-filters").json() == {"filters": {}}

    saved = client.put(
        "/api/settings/market-filters",
        json={"min_reviews": 100, "online_only": True, "seller_blocklist": "BigShop"},
    ).json()["filters"]
    assert saved["min_reviews"] == 100
    assert saved["online_only"] is True
    assert saved["seller_blocklist"] == "BigShop"

    bad = client.put("/api/settings/market-filters", json={"min_price": "5", "max_price": "1"})
    assert bad.status_code == 422


def test_category_filters_without_label_use_placeholder_and_buttons():
    html = """
<div class="lot-fields">
  <div class="form-group lot-field" data-id="type">
    <div class="lot-field-radio-box">
      <button type="button" class="btn btn-dark" value="">Усi</button>
      <input type="text" class="lot-field-input radio-box-value hidden" name="f-type" value="">
      <button type="button" class="btn btn-gray" value="Акции">Акции</button>
    </div>
  </div>
  <div class="form-group lot-field" data-id="method">
    <select class="form-control lot-field-input" name="f-method">
      <option value="">Способ пополнения</option>
      <option value="Подарком">Подарунком</option>
    </select>
  </div>
</div>
<select name="sort"><option value="">Not a filter</option><option value="price">Price</option></select>
"""
    page = parse_category_page(html)
    assert page.labels["method"] == "Способ пополнения"
    assert "type" not in page.labels
    assert page.value_labels["method"] == {"Подарком": "Подарунком"}
    assert page.value_labels["type"] == {"Акции": "Акции"}
    assert "sort" not in page.labels and len(page.value_labels) == 2


class RateLimitedOnce(FakeClient):
    """Answers 429 to the first `failures` category page requests."""

    failures = 0
    attempts = 0

    def __init__(self, key):
        super().__init__()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get_category_page(self, node_id):
        import httpx

        type(self).attempts += 1
        if type(self).attempts <= type(self).failures:
            request = httpx.Request("GET", "https://funpay.com/")
            raise httpx.HTTPStatusError("429", request=request, response=httpx.Response(429, request=request))
        return super().get_category_page(node_id)


@pytest.mark.parametrize("failures, status", [(2, 200), (99, 502)])
def test_analysis_retries_a_short_rate_limit(client, aion_category, monkeypatch, failures, status):
    from app.api import market as market_api

    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")
    monkeypatch.setattr(market_api, "RATE_LIMIT_RETRY_DELAYS", (0.0, 0.0))
    RateLimitedOnce.failures, RateLimitedOnce.attempts = failures, 0
    monkeypatch.setattr(deps, "FunPayClient", RateLimitedOnce)

    response = client.post(f"/api/market/{aion_category}/analysis", json={})

    assert response.status_code == status, response.text
    assert RateLimitedOnce.attempts == min(failures + 1, 3)
