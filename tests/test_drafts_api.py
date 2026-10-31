from decimal import Decimal

import pytest

from app.db.models import FunPayCategory, Publication


@pytest.fixture
def catalog(api_session_factory):
    """One game with an active and an inactive subcategory."""

    with api_session_factory() as db:
        game = FunPayCategory(kind="game", funpay_id=754, name="Abyss of Dungeons")
        db.add(game)
        db.flush()

        active = FunPayCategory(
            kind="lots", funpay_id=3486, name="Аккаунты", parent_id=game.id
        )
        inactive = FunPayCategory(
            kind="lots",
            funpay_id=3490,
            name="Прочее",
            parent_id=game.id,
            is_active=False,
        )
        db.add_all([active, inactive])
        db.commit()

        return {"game": game.id, "active": active.id, "inactive": inactive.id}


@pytest.fixture
def product(client, catalog):
    response = client.post(
        "/api/products",
        json={
            "name": "Акаунт рівня 60",
            "description": "Повний доступ до пошти",
            "purchase_cost": "5.00",
            "sale_price": "12.50",
            "funpay_subcategory_id": catalog["active"],
        },
    )
    assert response.status_code == 201
    return response.json()


def create_draft(client, product, **fields):
    response = client.post("/api/drafts", json={"product_id": product["id"], **fields})
    assert response.status_code == 201, response.text
    return response.json()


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


def test_draft_with_publication_cannot_be_deleted(client, product, api_session_factory):
    draft = create_draft(client, product)

    with api_session_factory() as db:
        db.add(Publication(draft_id=draft["id"], status="failed"))
        db.commit()

    response = client.delete(f"/api/drafts/{draft['id']}")
    assert response.status_code == 409

    other = create_draft(client, product)
    assert client.delete(f"/api/drafts/{other['id']}").status_code == 204
