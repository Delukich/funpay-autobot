import contextlib
from types import SimpleNamespace

from app.api import originals as api
from app.db.models import ListingDraft, Publication
from app.services.originals import find_originals, normalize


def add_copy(db, title, source_offer_id, title_en=None, kind="competitor", offer_id=None, category_id=None):
    draft = ListingDraft(title=title, title_en=title_en, description="d", source_offer_id=source_offer_id,
                         source_kind=kind, funpay_subcategory_id=category_id, status="published")
    db.add(draft)
    db.flush()
    if offer_id:
        db.add(Publication(draft_id=draft.id, status="published", funpay_offer_id=offer_id))
    db.commit()
    return draft


def test_normalize_drops_emoji_case_and_punctuation():
    assert normalize("💎 Castle Clash: 199 алмазов (x2) 📱") == ["castle", "clash", "199", "алмазов", "x2"]
    assert normalize("1️⃣ ШАГ — ✅Готово!") == ["1", "шаг", "готово"]
    assert normalize("🎮📈") == []


def test_match_levels(api_session_factory):
    with api_session_factory() as db:
        a = add_copy(db, "💎 Castle Clash: 199 алмазов (x2) 📱", 25546764, "💎 Castle Clash: 199 Diamonds (x2) 📱")
        b = add_copy(db, "💎 Castle Clash: 299 алмазов (x2) 📱", 25546775)
        add_copy(db, "Мій власний лот", 999, kind="own")

        exact = find_originals(db, "castle clash 199 алмазов x2")
        assert [(m.match, m.draft.id) for m in exact] == [("exact", a.id)]

        with_params = find_originals(db, "💎 Castle Clash: 199 алмазов (x2) 📱, Android, 199 бриллиантов (x2)")
        assert [(m.match, m.draft.id) for m in with_params] == [("with_params", a.id)]

        english = find_originals(db, "💎 Castle Clash: 199 Diamonds (x2) 📱")
        assert english[0].draft.id == a.id and english[0].match == "exact"

        similar = find_originals(db, "Castle Clash 299 алмаза x2")
        assert similar[0].draft.id == b.id and similar[0].match == "similar"

        assert find_originals(db, "Мій власний лот") == []  # own lots are not copies
        assert find_originals(db, "щось зовсім інше") == []
        assert find_originals(db, "🎮📈") == []


def test_search_api_returns_our_lot_and_original(client, api_session_factory, catalog):
    with api_session_factory() as db:
        add_copy(db, "Clash Royale: Буст 20 уровней БП 🎮📈", 70515386, offer_id=81915398,
                 category_id=catalog["active"])
    data = client.get("/api/originals/search", params={"q": "Clash Royale: Буст 20 уровней БП 🎮📈"}).json()
    match = data["matches"][0]
    assert match["match"] == "exact"
    assert match["our_offer_id"] == 81915398
    assert match["our_url"] == "https://funpay.com/lots/offer?id=81915398"
    assert match["original_url"] == "https://funpay.com/lots/offer?id=70515386"
    assert match["category"] == "Abyss of Dungeons → Аккаунты"
    assert client.get("/api/originals/search", params={"q": "нічого"}).json()["matches"] == []


def test_original_details_api(client, monkeypatch):
    detail = SimpleNamespace(offer_id=70515386, seller="inDignas", seller_id="777", auto_delivery=False,
                             params={"Тип буста": "Буст уровней БП"}, short_description="Коротко",
                             description="Повний опис")

    class Client:
        def get_offer_detail(self, offer_id):
            return detail

    monkeypatch.setattr(api, "funpay_client", lambda: contextlib.nullcontext(Client()))
    data = client.get("/api/originals/70515386").json()
    assert data["available"] is True and data["seller"] == "inDignas"
    assert data["seller_url"] == "https://funpay.com/users/777/"
    assert data["description"] == "Повний опис" and data["price"] is None

    detail.offer_id = 1  # FunPay redirected: the original is gone
    gone = client.get("/api/originals/70515386").json()
    assert gone["available"] is False


def test_find_original_has_its_own_page(client):
    page = client.get("/originals")
    assert page.status_code == 200
    assert 'id="original-query"' in page.text and "/api/originals/search" in page.text
    # The menu links to it; the overview no longer carries the search form.
    assert 'href="/originals"' in page.text
    assert 'id="original-query"' not in client.get("/").text
