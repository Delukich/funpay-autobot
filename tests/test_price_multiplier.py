from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.errors import ServiceError
from app.services import competitor_copy
from app.services.app_settings import copy_target_price


def test_target_price_is_competitor_price_times_multiplier():
    assert copy_target_price(Decimal("10"), Decimal("1.2")) == Decimal("12.00")
    assert copy_target_price(Decimal("3.33"), Decimal("1.5")) == Decimal("5.00")
    assert copy_target_price(Decimal("7.77"), Decimal("1")) == Decimal("7.77")


def test_copy_puts_the_seen_price_times_the_multiplier_into_the_form(monkeypatch):
    class FakeDB:
        def get(self, model, key):
            return SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44,
                                   copy_price_multiplier=Decimal("1.2"))

        def scalar(self, statement):
            return None

    source = SimpleNamespace(
        market=SimpleNamespace(title="Src", price=Decimal("3"), params={}, amount="1"),
        detail=SimpleNamespace(short_description="S", description="F", params={}),
        category="Cat", game="Game", node_id=44,
    )
    drafts = []
    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr(competitor_copy, "cached_page_and_form",
                        lambda client, category_id, node_id: (None, SimpleNamespace(get=lambda name: None)))
    monkeypatch.setattr(competitor_copy, "load_source_offer", lambda *a, **k: source)
    monkeypatch.setattr(competitor_copy, "_map_source_params", lambda s, p, f: {})
    monkeypatch.setattr(competitor_copy, "get_readiness_errors",
                        lambda db, draft: drafts.append(draft.price) or ["stop here"])
    texts = {"ru": {"title": "Назва", "description": "Опис"},
             "en": {"title": "Title", "description": "Description"}}
    with pytest.raises(ServiceError, match="stop here"):
        competitor_copy._copy_and_publish_source_offer_locked(FakeDB(), None, 1706, 1, texts)
    # The price seen in the original (3) x 1.2 goes into the form unchanged;
    # FunPay adds its own fee on top.
    assert drafts == [Decimal("3.60")]


def test_multiplier_is_saved_and_validated(client):
    assert Decimal(client.get("/api/auto-copy").json()["price_multiplier"]) == 1
    response = client.put("/api/auto-copy/price-multiplier", json={"multiplier": "1.2"})
    assert response.status_code == 200
    assert Decimal(response.json()["price_multiplier"]) == Decimal("1.2")
    assert client.put("/api/auto-copy/price-multiplier", json={"multiplier": "9"}).status_code == 422
    assert client.put("/api/auto-copy/price-multiplier", json={"multiplier": "0.1"}).status_code == 422
    client.put("/api/auto-copy/price-multiplier", json={"multiplier": "1"})
    assert Decimal(client.get("/api/auto-copy").json()["price_multiplier"]) == 1
