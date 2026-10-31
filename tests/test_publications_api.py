import pytest

from app.api import categories as categories_api
from app.db.models import Publication
from app.integrations.funpay.offers import FunPayPageError, parse_offer_form
from tests.conftest import create_draft
from tests.test_funpay_offers import FORM_44


@pytest.fixture
def ready_draft(client, product):
    draft = create_draft(
        client,
        product,
        title_en="Level 60 account",
        amount=2,
        extra_fields={"server_id": "194", "fields[level]": " ", "side_id": None},
    )
    response = client.patch(f"/api/drafts/{draft['id']}/status", json={"status": "ready"})
    assert response.status_code == 200
    return response.json()


def test_draft_offer_fields_round_trip(ready_draft):
    assert ready_draft["title_en"] == "Level 60 account"
    assert ready_draft["description_en"] is None
    assert ready_draft["amount"] == 2
    # Empty values are dropped.
    assert ready_draft["extra_fields"] == {"server_id": "194"}


def test_one_open_publication_per_draft(client, ready_draft):
    first = client.post(
        "/api/publications",
        json={"draft_id": ready_draft["id"], "make_active": False},
    )
    assert first.status_code == 201
    assert first.json()["make_active"] is False
    assert first.json()["attempts"] == 0

    second = client.post("/api/publications", json={"draft_id": ready_draft["id"]})
    assert second.status_code == 409


def test_queued_draft_cannot_be_edited(client, ready_draft):
    client.post("/api/publications", json={"draft_id": ready_draft["id"]})

    response = client.patch(
        f"/api/drafts/{ready_draft['id']}/status", json={"status": "draft"}
    )
    assert response.status_code == 409

    response = client.put(
        f"/api/drafts/{ready_draft['id']}",
        json={"title": "Changed", "description": "Changed", "price": "1"},
    )
    assert response.status_code == 409


def test_retry_failed_publication(client, ready_draft, api_session_factory):
    created = client.post("/api/publications", json={"draft_id": ready_draft["id"]}).json()

    assert client.post(f"/api/publications/{created['id']}/retry").status_code == 409

    with api_session_factory() as db:
        publication = db.get(Publication, created["id"])
        publication.status = "failed"
        publication.attempts = 3
        publication.error_message = "Немає зв'язку з FunPay."
        db.commit()

    response = client.post(f"/api/publications/{created['id']}/retry")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "pending"
    assert body["attempts"] == 0
    assert body["error_message"] is None


def test_published_draft_is_not_queued_again(client, ready_draft, api_session_factory):
    created = client.post("/api/publications", json={"draft_id": ready_draft["id"]}).json()

    with api_session_factory() as db:
        db.get(Publication, created["id"]).status = "published"
        db.commit()

    response = client.post("/api/publications", json={"draft_id": ready_draft["id"]})
    assert response.status_code == 409
    assert "вже опубліковано" in response.json()["detail"]


class FakeFunPayClient:
    error = None

    def __init__(self, key):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get_offer_form(self, node_id):
        if self.error:
            raise self.error
        return parse_offer_form(FORM_44)


def test_offer_form_endpoint(client, catalog, monkeypatch):
    monkeypatch.setattr(categories_api.settings, "FUNPAY_GOLDEN_KEY", "key")
    monkeypatch.setattr(categories_api, "FunPayClient", FakeFunPayClient)

    response = client.get(f"/api/categories/{catalog['active']}/offer-form")

    assert response.status_code == 200
    body = response.json()
    assert body["currency"] == "€"
    assert [field["name"] for field in body["fields"]] == [
        "server_id",
        "side_id",
        "fields[level]",
        "fields[class]",
    ]
    server = body["fields"][0]
    assert server["label"] == "Сервер"
    # The empty placeholder option is not returned.
    assert server["options"][0] == ["194", "(DE) Odin"]

    assert client.get(f"/api/categories/{catalog['game']}/offer-form").status_code == 404

    monkeypatch.setattr(FakeFunPayClient, "error", FunPayPageError("Доступ заборонено"))
    response = client.get(f"/api/categories/{catalog['active']}/offer-form")
    assert response.status_code == 502
    assert response.json()["detail"] == "Доступ заборонено"
