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
