from decimal import Decimal

import pytest

from app.api import market as market_api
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
              online=True, auto=False, promoted=False, **params):
    seller = seller or f"Seller{offer_id}"
    attrs = "".join(f' data-f-{key}="{value}"' for key, value in params.items())
    return f"""
<a href="https://funpay.com/uk/lots/offer?id={offer_id}" class="tc-item{' offer-promo offer-promoted' if promoted else ''}"
   {'data-online="1"' if online else ''} {'data-auto="1"' if auto else ''} data-server="194" data-side="11"{attrs}>
  <div class="tc-server hidden-xs">(DE) Odin</div>
  <div class="tc-side hidden-xs">Асмодиане (Asmodians)</div>
  <div class="tc-desc"><div class="tc-desc-text">{title}</div></div>
  <div class="tc-user"><div class="media media-user online style-circle"><div class="media-body">
    <div class="media-user-name"> <span class="pseudo-a">{seller}</span> </div>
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
    + offer_row(3, "Аккаунт 60 уровень", "18", reviews=5, online=False, level="60", **{"class": "целитель"})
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
    monkeypatch.setattr(market_api.settings, "FUNPAY_GOLDEN_KEY", "key")

    class Factory(FakeClient):
        def __init__(self, key):
            super().__init__()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(market_api, "FunPayClient", Factory)

    analysis = client.get(f"/api/market/{aion_category}/analysis")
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
    assert suggestion.json()["price"] == "20.00"
    assert suggestion.json()["comparable"]["count"] == 3


def test_market_category_setting(client, catalog):
    assert client.get("/api/settings/market-category").json() == {"category": None}

    saved = client.put("/api/settings/market-category", json={"category_id": catalog["active"]})
    assert saved.json()["category"]["id"] == catalog["active"]

    assert client.put(
        "/api/settings/market-category", json={"category_id": catalog["game"]}
    ).status_code == 422


def test_seller_filter_matches_and_validates():
    from app.services.market import MarketError, SellerFilter

    page = parse_category_page(PAGE)
    no_reviews = page.offers[0].__class__(offer_id=9, url="u", rating=None, reviews=0)

    assert SellerFilter().active is False
    assert SellerFilter(min_rating=0).matches(no_reviews) is True
    assert SellerFilter(min_rating=1).matches(no_reviews) is False

    selected = SellerFilter(min_reviews=50, max_reviews=500)
    assert [o.offer_id for o in page.offers if selected.matches(o)] == [2, 4]

    with pytest.raises(MarketError, match="рейтингу"):
        SellerFilter(min_rating=5, max_rating=3).validate()
    with pytest.raises(MarketError, match="відгуків"):
        SellerFilter(min_reviews=10, max_reviews=1).validate()


def test_analysis_with_seller_filter_uses_cached_page(api_session_factory, aion_category):
    from app.services.market import SellerFilter

    client = FakeClient()
    with api_session_factory() as db:
        full = analyze_category(db, client, aion_category)
        filtered = analyze_category(
            db, client, aion_category, filters=SellerFilter(min_reviews=50, max_reviews=500)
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
    monkeypatch.setattr(market_api.settings, "FUNPAY_GOLDEN_KEY", "key")

    class Factory(FakeClient):
        def __init__(self, key):
            super().__init__()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(market_api, "FunPayClient", Factory)
    url = f"/api/market/{aion_category}/analysis"

    body = client.get(url, params={"min_reviews": 50, "max_reviews": 500}).json()
    assert body["matched"] == 2
    assert body["filters"] == {"min_rating": None, "max_rating": None, "min_reviews": 50, "max_reviews": 500}

    assert client.get(url, params={"min_rating": 4, "max_rating": 2}).status_code == 422
    assert client.get(url, params={"max_rating": 6}).status_code == 422

    nobody = client.get(url, params={"min_reviews": 100000})
    assert nobody.status_code == 404
    assert "Розшир діапазон" in nobody.json()["detail"]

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
