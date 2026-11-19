from app.integrations.funpay.market import MarketOffer
from app.services.market import rank_candidates


def offers():
    shop = [MarketOffer(offer_id=i, url="u", seller="Shop", rating=5, reviews=1000, price=10 + i) for i in range(4)]
    others = [MarketOffer(offer_id=10 + i, url="u", seller=f"S{i}", rating=5, reviews=5, price=1 + i) for i in range(2)]
    return shop + others


def sellers(ranked):
    return [offer.seller for offer in ranked]


def test_per_seller_limit_applies_to_every_order():
    for sort in ("strongest", "cheapest", "reviews"):
        assert sellers(rank_candidates(offers(), sort, per_seller=1)).count("Shop") == 1
        assert sellers(rank_candidates(offers(), sort, per_seller=3)).count("Shop") == 3
        assert sellers(rank_candidates(offers(), sort, per_seller=0)).count("Shop") == 4  # no limit


def test_settings_have_defaults_and_are_saved(client):
    state = client.get("/api/auto-copy").json()
    assert state["max_offers_per_seller"] == 2
    assert state["photo_upload_pause_seconds"] == 0  # tests run without the pause

    state = client.put("/api/auto-copy/per-seller", json={"max_offers_per_seller": 5}).json()
    assert state["max_offers_per_seller"] == 5
    state = client.put("/api/auto-copy/photos", json={"photo_upload_pause_seconds": 12}).json()
    assert state["photo_upload_pause_seconds"] == 12
    assert state["copy_without_photos"] is False  # the other photo option is untouched

    assert client.put("/api/auto-copy/per-seller", json={"max_offers_per_seller": 51}).status_code == 422
    assert client.put("/api/auto-copy/photos", json={"photo_upload_pause_seconds": 121}).status_code == 422


def test_copy_candidates_use_the_saved_limit(api_session_factory, monkeypatch):
    from app.db.models import AppSettings
    from app.services import market

    monkeypatch.setattr(market, "_load_matched_offers", lambda *a, **k: (None,) * 7 + (offers(),))
    with api_session_factory() as db:
        db.add(AppSettings(id=1, copy_max_per_seller=1))
        db.commit()
        ranked = market.copy_candidates(db, None, 1)
    assert sellers(ranked).count("Shop") == 1
