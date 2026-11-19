from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.errors import ServiceError
from app.services import competitor_copy

TEXTS = {"ru": {"title": "Назва", "description": "Опис"},
         "en": {"title": "Title", "description": "Description"}}


class FakeDB:
    def get(self, model, key):
        return SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44,
                               copy_price_multiplier=None)

    def scalar(self, statement):
        return None


def stock_of_copy(monkeypatch, shown_amount, detail_params=None, has_amount_field=True, error="stop here"):
    """The stock that ends up in the draft of a copy (None = no stock field)."""
    source = SimpleNamespace(
        market=SimpleNamespace(title="Src", price=Decimal("3"), params={}, amount=shown_amount),
        detail=SimpleNamespace(short_description="S", description="F", params=detail_params or {}),
        category="Cat", game="Game", node_id=44,
    )
    form = SimpleNamespace(get=lambda name: object() if name == "amount" and has_amount_field else None)
    seen = []
    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr(competitor_copy, "cached_page_and_form", lambda client, category_id, node_id: (None, form))
    monkeypatch.setattr(competitor_copy, "load_source_offer", lambda *a, **k: source)
    monkeypatch.setattr(competitor_copy, "_map_source_params", lambda s, p, f: {})
    monkeypatch.setattr(competitor_copy, "get_readiness_errors",
                        lambda db, draft: seen.append(draft.amount) or ["stop here"])
    with pytest.raises(ServiceError, match=error):
        competitor_copy._copy_and_publish_source_offer_locked(FakeDB(), None, 1706, 1, TEXTS)
    return seen[0] if seen else None


def test_missing_stock_means_one_item(monkeypatch):
    assert stock_of_copy(monkeypatch, None) == 1
    assert stock_of_copy(monkeypatch, "") == 1
    assert stock_of_copy(monkeypatch, "  ") == 1


def test_shown_stock_is_kept(monkeypatch):
    assert stock_of_copy(monkeypatch, "5") == 5
    assert stock_of_copy(monkeypatch, "1 250") == 1250


def test_stock_from_the_offer_page_is_used_before_the_default(monkeypatch):
    assert stock_of_copy(monkeypatch, None, {"Наявність": "7 шт."}) == 7


def test_unreadable_shown_stock_still_stops_the_copy(monkeypatch):
    # The error comes before the draft is even built.
    assert stock_of_copy(monkeypatch, "1,5", error="неоднозначна") is None


def test_categories_without_a_stock_field_get_no_stock(monkeypatch):
    assert stock_of_copy(monkeypatch, None, has_amount_field=False) is None
