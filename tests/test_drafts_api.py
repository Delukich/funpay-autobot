import pytest
from sqlalchemy import select
from decimal import Decimal

from app.db.models import FunPayCategory, Publication
from tests.conftest import catalog, create_draft
from app.api import drafts as drafts_api
from app.integrations.funpay.offers import OfferForm, OfferFormField, OwnOffer


def test_product_rejects_game_or_inactive_category(client, catalog):
    for category_id in (catalog["game"], catalog["inactive"], 999):
        response = client.post(
            "/api/products",
            json={"name": "X", "funpay_subcategory_id": category_id},
        )
        assert response.status_code == 422


def test_product_returns_category_with_game(product):
    assert product["category"]["name"] == "Аккаунты"
    assert product["category"]["game"]["name"] == "Abyss of Dungeons"


def test_draft_takes_defaults_from_product(client, product, catalog):
    draft = create_draft(client, product)

    assert draft["title"] == "Акаунт рівня 60"
    assert draft["description"] == "Повний доступ до пошти"
    assert Decimal(draft["price"]) == Decimal("12.50")
    assert draft["funpay_subcategory_id"] == catalog["active"]
    assert draft["category"]["game"]["funpay_id"] == 754
    assert draft["readiness_errors"] == []


def test_explicit_fields_override_product(client, product):
    draft = create_draft(
        client,
        product,
        title="Свій заголовок",
        price="20",
        funpay_subcategory_id=None,
    )

    assert draft["title"] == "Свій заголовок"
    assert Decimal(draft["price"]) == Decimal("20")
    assert draft["category"] is None
    assert "Обери категорію FunPay." in draft["readiness_errors"]


def test_draft_without_description_needs_one(client, catalog):
    product = client.post("/api/products", json={"name": "Без опису"}).json()

    response = client.post("/api/drafts", json={"product_id": product["id"]})
    assert response.status_code == 422


def test_draft_rejects_inactive_category(client, product, catalog):
    response = client.post(
        "/api/drafts",
        json={"product_id": product["id"], "funpay_subcategory_id": catalog["inactive"]},
    )
    assert response.status_code == 422
    assert "більше не доступна" in response.json()["detail"]


def test_ready_requires_price_and_category(client, product):
    draft = create_draft(client, product, price=None, funpay_subcategory_id=None)

    response = client.patch(f"/api/drafts/{draft['id']}/status", json={"status": "ready"})

    assert response.status_code == 422
    assert "ціну" in response.json()["detail"]
    assert "категорію" in response.json()["detail"]


def test_ready_draft_cannot_lose_category(client, product):
    draft = create_draft(client, product)
    assert client.patch(
        f"/api/drafts/{draft['id']}/status", json={"status": "ready"}
    ).status_code == 200

    response = client.put(
        f"/api/drafts/{draft['id']}",
        json={
            "title": draft["title"],
            "description": draft["description"],
            "price": draft["price"],
            "funpay_subcategory_id": None,
        },
    )
    assert response.status_code == 422

    saved = client.get(f"/api/drafts/{draft['id']}").json()
    assert saved["funpay_subcategory_id"] == draft["funpay_subcategory_id"]


def test_update_keeps_existing_category_even_if_deactivated(
    client, product, catalog, api_session_factory
):
    draft = create_draft(client, product)

    with api_session_factory() as db:
        db.get(FunPayCategory, catalog["active"]).is_active = False
        db.commit()

    response = client.put(
        f"/api/drafts/{draft['id']}",
        json={
            "title": "Новий заголовок",
            "description": draft["description"],
            "price": draft["price"],
            "funpay_subcategory_id": catalog["active"],
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["category"]["is_active"] is False
    assert any("більше не доступна" in error for error in body["readiness_errors"])


def test_publication_rechecks_readiness(client, product, catalog, api_session_factory):
    draft = create_draft(client, product)
    client.patch(f"/api/drafts/{draft['id']}/status", json={"status": "ready"})

    with api_session_factory() as db:
        db.get(FunPayCategory, catalog["active"]).is_active = False
        db.commit()

    response = client.post("/api/publications", json={"draft_id": draft["id"]})
    assert response.status_code == 422


@pytest.mark.parametrize("publication, deletable", [
    ({"status": "cancelled"}, True),
    ({"status": "failed", "error_message": "Помилка FunPay"}, True),
    ({"status": "published", "funpay_offer_id": 5, "offer_state": "deleted"}, True),
    ({"status": "published", "funpay_offer_id": 5, "offer_state": "missing"}, True),
    ({"status": "pending"}, False),
    ({"status": "processing"}, False),
    ({"status": "manual"}, False),
    ({"status": "published", "funpay_offer_id": 5, "offer_state": "active"}, False),
    ({"status": "published", "funpay_offer_id": 5, "offer_state": None}, False),
    ({"status": "failed", "error_message": "[FUNPAY_RESULT_UNCERTAIN] x"}, False),
])
def test_draft_delete_keeps_only_live_or_unresolved_publications(
    client, product, api_session_factory, publication, deletable
):
    draft = create_draft(client, product)
    with api_session_factory() as db:
        db.add(Publication(draft_id=draft["id"], **publication))
        db.commit()

    response = client.delete(f"/api/drafts/{draft['id']}")

    if deletable:
        assert response.status_code == 204
        with api_session_factory() as db:
            assert db.scalars(select(Publication)).all() == []
    else:
        assert response.status_code == 409
        assert response.json()["detail"]
        assert client.get(f"/api/drafts/{draft['id']}").status_code == 200


def test_draft_with_mixed_history_is_blocked_by_live_offer(client, product, api_session_factory):
    draft = create_draft(client, product)
    with api_session_factory() as db:
        db.add_all([
            Publication(draft_id=draft["id"], status="cancelled"),
            Publication(draft_id=draft["id"], status="published", funpay_offer_id=9,
                        offer_state="active"),
        ])
        db.commit()
    response = client.delete(f"/api/drafts/{draft['id']}")
    assert response.status_code == 409
    assert "#9" in response.json()["detail"]


def test_catalog_stats(client, catalog):
    stats = client.get("/api/categories/stats").json()

    assert stats == {
        "games": 1,
        "subcategories": 1,
        "inactive_subcategories": 1,
        "synced_at": None,
    }


def test_product_with_drafts_cannot_be_deleted(client, product):
    draft = create_draft(client, product)

    response = client.delete(f"/api/products/{product['id']}")
    assert response.status_code == 409
    assert "чернетки (1)" in response.json()["detail"]

    assert client.delete(f"/api/drafts/{draft['id']}").status_code == 204
    assert client.delete(f"/api/products/{product['id']}").status_code == 204
    assert client.delete(f"/api/products/{product['id']}").status_code == 404

def test_create_draft_from_own_offer(client, catalog, monkeypatch):
    fields = [
        OfferFormField("fields[summary][ru]", "text", value="Акаунт рівня 90"),
        OfferFormField("fields[summary][en]", "text", value="Level 90 account"),
        OfferFormField("fields[desc][ru]", "textarea", value="Повний доступ"),
        OfferFormField("fields[desc][en]", "textarea", value="Full access"),
        OfferFormField("fields[payment_msg][ru]", "textarea", value="Дякую за покупку"),
        OfferFormField("fields[payment_msg][en]", "textarea", value="Thanks for purchase"),
        OfferFormField("fields[images]", "text", value="image-data"),
        OfferFormField("price", "text", value="25.50"),
        OfferFormField("amount", "text", value="3"),
        OfferFormField("auto_delivery", "checkbox", checked=True),
        OfferFormField("secrets", "textarea", value="CODE-1\nCODE-2"),
        OfferFormField("server_id", "select", value="eu"),
        OfferFormField("fields[bonus]", "checkbox", checked=True),
        OfferFormField("fields[optional]", "checkbox", checked=False),
    ]

    form = OfferForm(
        action="/lots/offerSave",
        hidden={"csrf_token": "test", "offer_id": "123", "node_id": "3486"},
        fields=fields,
    )

    own_offer = OwnOffer(
        offer_id=123,
        summary="Акаунт рівня 90",
        amount="3",
        price=Decimal("25.50"),
        is_active=True,
    )

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_own_offers(self, node_id):
            assert node_id == 3486
            return [own_offer]

        def get_offer_form(self, node_id, offer_id):
            assert node_id == 3486
            assert offer_id == 123
            return form

    monkeypatch.setattr(drafts_api, "funpay_client", lambda: FakeClient())

    response = client.post(
        "/api/drafts/from-own-offer",
        json={
            "category_id": catalog["active"],
            "offer_id": 123,
        },
    )

    assert response.status_code == 201, response.text
    draft = response.json()

    assert draft["source_offer_id"] == 123
    assert draft["source_kind"] == "own"
    assert draft["title"] == "Акаунт рівня 90"
    assert draft["title_en"] == "Level 90 account"
    assert draft["description"] == "Повний доступ"
    assert draft["description_en"] == "Full access"
    assert draft["payment_msg"] == "Дякую за покупку"
    assert draft["payment_msg_en"] == "Thanks for purchase"
    assert draft["images"] == "image-data"
    assert Decimal(draft["price"]) == Decimal("25.50")
    assert draft["amount"] == 3
    assert draft["auto_delivery_enabled"] is True
    assert draft["auto_delivery_items"] == "CODE-1\nCODE-2"
    assert draft["extra_fields"] == {
        "server_id": "eu",
        "fields[bonus]": True,
        "fields[optional]": False,
    }

def test_create_draft_rejects_foreign_offer(client, catalog, monkeypatch):
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_own_offers(self, node_id):
            return [
                OwnOffer(
                    offer_id=456,
                    summary="Мій інший лот",
                    amount="1",
                    price=Decimal("10"),
                    is_active=True,
                )
            ]

        def get_offer_form(self, node_id, offer_id):
            raise AssertionError("Форма чужого лота не повинна завантажуватися")

    monkeypatch.setattr(drafts_api, "funpay_client", lambda: FakeClient())

    response = client.post(
        "/api/drafts/from-own-offer",
        json={
            "category_id": catalog["active"],
            "offer_id": 123,
        },
    )

    assert response.status_code == 404
    assert "серед твоїх оголошень" in response.json()["detail"]

def test_create_draft_rejects_mismatched_form_offer_id(
    client, catalog, monkeypatch
):
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_own_offers(self, node_id):
            return [
                OwnOffer(
                    offer_id=123,
                    summary="Мій лот",
                    amount="1",
                    price=Decimal("10"),
                    is_active=True,
                )
            ]

        def get_offer_form(self, node_id, offer_id):
            return OfferForm(
                action="/lots/offerSave",
                hidden={"csrf_token": "test", "offer_id": "999"},
                fields=[],
            )

    monkeypatch.setattr(drafts_api, "funpay_client", lambda: FakeClient())

    response = client.post(
        "/api/drafts/from-own-offer",
        json={
            "category_id": catalog["active"],
            "offer_id": 123,
        },
    )

    assert response.status_code == 502
    assert "іншого оголошення" in response.json()["detail"]

def test_create_draft_rejects_non_lots_category(
    client, api_session_factory, catalog, monkeypatch
):
    with api_session_factory() as db:
        category = FunPayCategory(
            name="Тестова категорія",
            funpay_id=9999,
            kind="chips",
            parent_id=catalog["game"],
            is_active=True,
        )
        db.add(category)
        db.commit()
        db.refresh(category)
        category_id = category.id

    def fail_if_called(*args, **kwargs):
        raise AssertionError("FunPay не повинен викликатися")

    monkeypatch.setattr(drafts_api, "funpay_client", fail_if_called)

    response = client.post(
        "/api/drafts/from-own-offer",
        json={
            "category_id": category_id,
            "offer_id": 123,
        },
    )

    assert response.status_code == 422
    assert "категорій із лотами" in response.json()["detail"]

def test_create_draft_rejects_non_lots_category(
    client, api_session_factory, catalog, monkeypatch
):
    with api_session_factory() as db:
        category = FunPayCategory(
            name="Тестова категорія",
            funpay_id=9999,
            kind="chips",
            parent_id=catalog["game"],
            is_active=True,
        )
        db.add(category)
        db.commit()
        db.refresh(category)
        category_id = category.id

    def fail_if_called(*args, **kwargs):
        raise AssertionError("FunPay не повинен викликатися")

    monkeypatch.setattr(drafts_api, "funpay_client", fail_if_called)

    response = client.post(
        "/api/drafts/from-own-offer",
        json={
            "category_id": category_id,
            "offer_id": 123,
        },
    )

    assert response.status_code == 422
    assert "категорій із лотами" in response.json()["detail"]


from app.db.models import Publication


def test_rewrite_draft_in_russian_returns_preview_without_saving(
    client, product, monkeypatch
):
    draft = create_draft(client, product)
    calls = []

    def fake_rewrite_listing_text(title, description, language):
        calls.append((title, description, language))
        return {
            "title": "Улучшенный аккаунт",
            "description": "Подробное описание аккаунта",
        }

    monkeypatch.setattr(
        drafts_api, "rewrite_listing_text", fake_rewrite_listing_text
    )

    response = client.post(
        f"/api/drafts/{draft['id']}/rewrite",
        json={"language": "ru"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "title": "Улучшенный аккаунт",
        "description": "Подробное описание аккаунта",
    }
    assert calls == [
        (draft["title"], draft["description"], "ru")
    ]

    saved = client.get(f"/api/drafts/{draft['id']}").json()
    assert saved["title"] == draft["title"]
    assert saved["description"] == draft["description"]


def test_rewrite_draft_in_english_uses_english_fields(
    client, product, monkeypatch
):
    draft = create_draft(
        client,
        product,
        title_en="Level 60 account",
        description_en="Full email access",
    )
    calls = []

    def fake_rewrite_listing_text(title, description, language):
        calls.append((title, description, language))
        return {"title": "Improved account", "description": "Full access included"}

    monkeypatch.setattr(
        drafts_api, "rewrite_listing_text", fake_rewrite_listing_text
    )

    response = client.post(
        f"/api/drafts/{draft['id']}/rewrite",
        json={"language": "en"},
    )

    assert response.status_code == 200
    assert calls == [
        ("Level 60 account", "Full email access", "en")
    ]


def test_rewrite_draft_english_is_written_from_main_text_when_missing(
    client, product, monkeypatch
):
    draft = create_draft(client, product)
    calls = []

    def fake_rewrite(title, description, language):
        calls.append((title, description, language))
        return {"title": "EN title", "description": "EN description"}

    monkeypatch.setattr(drafts_api, "rewrite_listing_text", fake_rewrite)

    response = client.post(f"/api/drafts/{draft['id']}/rewrite", json={"language": "en"})

    assert response.status_code == 200
    assert calls == [(draft["title"], draft["description"], "en")]


def test_rewrite_draft_uses_unsaved_editor_text(client, product, monkeypatch):
    draft = create_draft(client, product)
    calls = []

    def fake_rewrite(title, description, language):
        calls.append((title, description))
        return {"title": "T", "description": "D"}

    monkeypatch.setattr(drafts_api, "rewrite_listing_text", fake_rewrite)
    response = client.post(f"/api/drafts/{draft['id']}/rewrite",
                           json={"language": "ru", "title": "Новий", "description": "Текст з форми"})
    assert response.status_code == 200
    assert calls == [("Новий", "Текст з форми")]


def test_rewrite_draft_rejects_unsupported_language(client, product):
    draft = create_draft(client, product)

    response = client.post(
        f"/api/drafts/{draft['id']}/rewrite",
        json={"language": "uk"},
    )

    assert response.status_code == 422


def test_rewrite_draft_rejects_queued_draft(
    client, product, api_session_factory, monkeypatch
):
    draft = create_draft(client, product)

    with api_session_factory() as db:
        db.add(Publication(draft_id=draft["id"], status="pending"))
        db.commit()

    def fail_if_called(*args, **kwargs):
        raise AssertionError("локальна модель не повинна викликатися")

    monkeypatch.setattr(
        drafts_api, "rewrite_listing_text", fail_if_called
    )

    response = client.post(
        f"/api/drafts/{draft['id']}/rewrite",
        json={"language": "ru"},
    )

    assert response.status_code == 409


def test_rewrite_draft_returns_502_on_local_ai_error(
    client, product, monkeypatch
):
    draft = create_draft(client, product)

    def fail_rewrite(*args, **kwargs):
        raise drafts_api.AITextError("Помилка Ollama")

    monkeypatch.setattr(
        drafts_api, "rewrite_listing_text", fail_rewrite
    )

    response = client.post(
        f"/api/drafts/{draft['id']}/rewrite",
        json={"language": "ru"},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "Помилка Ollama"
