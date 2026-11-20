from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services import original_details


class FakeDB:
    def __init__(self, category=None):
        self.category = category

    def get(self, model, category_id):
        return self.category


def test_original_details_combines_detail_and_category_data(monkeypatch):
    detail = SimpleNamespace(
        offer_id=12345,
        seller="seller123",
        seller_id="777",
        auto_delivery=True,
        params={"Platform": "Android"},
        short_description="Short description",
        description="Full description",
        images=["https://funpay.com/image.jpg"],
    )

    offer = SimpleNamespace(
        offer_id=12345,
        seller="seller123",
        seller_id="777",
        title="Test offer",
        price=Decimal("10.50"),
        amount="100",
        currency="USD",
        auto_delivery=True,
    )

    category = SimpleNamespace(id=10, funpay_id=20)
    db = FakeDB(category)

    class FakeClient:
        def get_offer_detail(self, offer_id):
            assert offer_id == 12345
            return detail

    monkeypatch.setattr(
        original_details,
        "cached_page_and_form",
        lambda client, category_id, node_id, require_form=True: (
            SimpleNamespace(offers=[offer]),
            None,
        ),
    )
    monkeypatch.setattr(
        original_details,
        "funpay_currency",
        lambda db: "USD",
    )

    result = original_details.get_original_details(
        db=db,
        client=FakeClient(),
        offer_id=12345,
        category_id=10,
    )

    assert result["available"] is True
    assert result["seller"] == "seller123"
    assert result["seller_id"] == "777"
    assert result["seller_url"] == "https://funpay.com/users/777/"
    assert result["title"] == "Test offer"
    assert result["price"] == Decimal("10.50")
    assert result["amount"] == "100"
    assert result["currency"] == "USD"
    assert result["auto_delivery"] is True
    assert result["params"] == {"Platform": "Android"}
    assert result["short_description"] == "Short description"
    assert result["description"] == "Full description"
    assert result["images"] == ["https://funpay.com/image.jpg"]


def test_original_details_without_category(monkeypatch):
    detail = SimpleNamespace(
        offer_id=12345,
        seller="seller123",
        seller_id="777",
        auto_delivery=False,
        params={},
        short_description="",
        description="",
        images=[],
    )

    class FakeClient:
        def get_offer_detail(self, offer_id):
            return detail

    monkeypatch.setattr(
        original_details,
        "funpay_currency",
        lambda db: "USD",
    )

    result = original_details.get_original_details(
        db=FakeDB(),
        client=FakeClient(),
        offer_id=12345,
    )

    assert result["available"] is True
    assert result["seller"] == "seller123"
    assert result["title"] is None
    assert result["price"] is None
    assert result["amount"] is None
    assert result["currency"] == "USD"


def test_original_details_detects_redirected_offer(monkeypatch):
    detail = SimpleNamespace(
        offer_id=99999,
        seller="another_seller",
        seller_id="888",
        auto_delivery=False,
        params={},
        short_description="",
        description="",
        images=[],
    )

    class FakeClient:
        def get_offer_detail(self, offer_id):
            return detail

    monkeypatch.setattr(
        original_details,
        "funpay_currency",
        lambda db: "USD",
    )

    result = original_details.get_original_details(
        db=FakeDB(),
        client=FakeClient(),
        offer_id=12345,
    )

    assert result["available"] is False
    assert result["seller"] is None
    assert result["seller_id"] is None
    assert result["title"] is None


def test_original_details_rejects_invalid_offer_id():
    with pytest.raises(ValueError, match="ID"):
        original_details.get_original_details(
            db=FakeDB(),
            client=SimpleNamespace(),
            offer_id=0,
        )


def test_redirected_offer_is_unavailable_even_if_category_cache_has_it(monkeypatch):
    detail = SimpleNamespace(
        offer_id=99999,
        seller="another_seller",
        seller_id="888",
        auto_delivery=False,
        params={},
        short_description="",
        description="",
        images=[],
    )
    stale_offer = SimpleNamespace(
        offer_id=12345,
        seller="old_seller",
        seller_id="777",
        title="Stale offer",
        price=Decimal("10"),
        amount="1",
        currency="USD",
        auto_delivery=False,
    )
    category = SimpleNamespace(id=10, funpay_id=20)

    class FakeClient:
        def get_offer_detail(self, offer_id):
            return detail

    monkeypatch.setattr(
        original_details,
        "cached_page_and_form",
        lambda client, category_id, node_id, require_form=True: (
            SimpleNamespace(offers=[stale_offer]),
            None,
        ),
    )
    monkeypatch.setattr(original_details, "funpay_currency", lambda db: "USD")

    result = original_details.get_original_details(
        db=FakeDB(category),
        client=FakeClient(),
        offer_id=12345,
        category_id=10,
    )

    assert result["available"] is False
    assert result["seller"] is None
    assert result["title"] is None
    assert result["price"] is None
