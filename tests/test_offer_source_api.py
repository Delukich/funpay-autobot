from app.api import deps
from app.integrations.funpay.offer_detail import OfferDetail
from tests.test_market import PAGE


def test_get_source_offer_api(client, catalog, monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")

    class FakeClient:
        def __init__(self, key):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_category_page(self, node_id):
            assert node_id == 3486
            return PAGE

        def get_offer_detail(self, offer_id):
            assert offer_id == 1
            return OfferDetail(
                offer_id=1,
                seller_id="9001",
                seller="Seller1",
                auto_delivery=True,
                params={"Рівень": "90"},
                short_description="Короткий опис",
                description="Повний опис",
                images=["https://example.com/image.jpg"],
            )

    monkeypatch.setattr(deps, "FunPayClient", FakeClient)

    response = client.get(
        f"/api/market/{catalog['active']}/offers/1/source"
    )

    assert response.status_code == 200, response.text
    body = response.json()

    assert body["game"] == "Abyss of Dungeons"
    assert body["category"] == "Аккаунты"
    assert body["market"]["offer_id"] == 1
    assert body["market"]["title"] == "🔥 Аккаунт 90 уровень, Заклинатель"
    assert body["market"]["price"] == "40.5"
    assert body["detail"]["description"] == "Повний опис"
    assert body["detail"]["images"] == ["https://example.com/image.jpg"]


def test_get_source_offer_not_in_category(client, catalog, monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")

    class FakeClient:
        def __init__(self, key):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_category_page(self, node_id):
            return PAGE

    monkeypatch.setattr(deps, "FunPayClient", FakeClient)

    response = client.get(
        f"/api/market/{catalog['active']}/offers/999/source"
    )

    assert response.status_code == 404
    assert "не знайдено" in response.json()["detail"].lower()


def test_get_source_offer_invalid_category(client, catalog, monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")

    class FakeClient:
        def __init__(self, key):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(deps, "FunPayClient", FakeClient)

    response = client.get(
        f"/api/market/{catalog['game']}/offers/1/source"
    )

    assert response.status_code == 404


def test_load_source_offer_reuses_given_page_and_refetches_when_missing():
    from types import SimpleNamespace
    from app.integrations.funpay.market import CategoryPage, MarketOffer
    from app.services import offer_source

    fetched = []

    class Client:
        def get_category_page(self, node_id):
            fetched.append(node_id)
            return "<html></html>"

        def get_offer_detail(self, offer_id):
            return SimpleNamespace(offer_id=offer_id)

    item = SimpleNamespace(subcategory=SimpleNamespace(funpay_id=44, name="Lots"),
                           game=SimpleNamespace(name="Game", region=None))
    original = offer_source.require_active_subcategory
    offer_source.require_active_subcategory = lambda db, category_id: item
    try:
        page = CategoryPage(offers=[MarketOffer(offer_id=7, url="")], labels={}, value_labels={})
        source = offer_source.load_source_offer(None, Client(), 1, 7, page=page)
        assert source.market.offer_id == 7 and fetched == []
        with __import__("pytest").raises(offer_source.ServiceError):
            offer_source.load_source_offer(None, Client(), 1, 8, page=page)
        assert fetched == [44]  # offer missing from the cached page -> fresh page loaded
    finally:
        offer_source.require_active_subcategory = original
