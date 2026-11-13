from decimal import Decimal

import pytest

from app.api import deps
from app.db.models import Publication
from app.integrations.funpay.offers import OwnOffer
from app.services.funpay_publisher import UNCERTAIN_PUBLISH_MARKER
from app.services.publications import (
    PublicationServiceError,
    confirm_manual_publication,
    parse_offer_reference,
)
from tests.conftest import create_draft


@pytest.fixture
def ready_draft(client, product):
    draft = create_draft(client, product, title_en="Level 60 account", amount=2)
    assert client.patch(f"/api/drafts/{draft['id']}/status", json={"status": "ready"}).status_code == 200
    return draft


@pytest.fixture
def manual_task(client, ready_draft):
    response = client.post(
        "/api/publications",
        json={"draft_id": ready_draft["id"], "mode": "manual", "make_active": False},
    )
    assert response.status_code == 201, response.text
    return response.json()


class FakeFunPay:
    offers = []

    def __init__(self, key):
        pass

    def get_own_offers(self, node_id):
        self.node_id = node_id
        return self.offers

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


@pytest.fixture
def funpay(monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")
    monkeypatch.setattr(deps, "FunPayClient", FakeFunPay)
    FakeFunPay.offers = []
    return FakeFunPay


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("80951666", 80951666),
        (" https://funpay.com/uk/lots/offerEdit?node=3486&offer=80951666 ", 80951666),
        ("https://funpay.com/lots/offer?id=123", 123),
    ],
)
def test_parse_offer_reference(value, expected):
    assert parse_offer_reference(value) == expected


def test_parse_offer_reference_rejects_garbage():
    with pytest.raises(PublicationServiceError):
        parse_offer_reference("https://funpay.com/lots/3486/")


def test_manual_task_is_not_picked_by_worker_and_locks_draft(client, manual_task, ready_draft):
    assert manual_task["status"] == "manual"
    assert manual_task["mode"] == "manual"

    # One open task per draft, including manual ones.
    assert client.post("/api/publications", json={"draft_id": ready_draft["id"]}).status_code == 409
    assert client.patch(
        f"/api/drafts/{ready_draft['id']}/status", json={"status": "draft"}
    ).status_code == 409


def test_manual_cannot_be_scheduled(client, ready_draft):
    response = client.post(
        "/api/publications",
        json={
            "draft_id": ready_draft["id"],
            "mode": "manual",
            "scheduled_at": "2099-01-01T10:00:00+00:00",
        },
    )
    assert response.status_code == 422


def test_manual_data(client, manual_task):
    data = client.get(f"/api/publications/{manual_task['id']}/manual-data").json()

    assert data["offer_form_url"] == "https://funpay.com/lots/offerEdit?node=3486"
    assert data["title"] == "Акаунт рівня 60"
    assert data["title_en"] == "Level 60 account"
    # Empty English description falls back to the main one.
    assert data["description_en"] == data["description"]
    assert data["amount"] == 2
    assert data["make_active"] is False


def test_confirm_checks_offer_on_funpay(client, manual_task, ready_draft, funpay):
    response = client.post(
        f"/api/publications/{manual_task['id']}/confirm", json={"offer": "80951666"}
    )
    assert response.status_code == 422
    assert "Лота #80951666 немає" in response.json()["detail"]

    funpay.offers = [
        OwnOffer(offer_id=80951666, summary="x", amount="2", price=Decimal("12.5"), is_active=False)
    ]
    response = client.post(
        f"/api/publications/{manual_task['id']}/confirm",
        json={"offer": "https://funpay.com/uk/lots/offerEdit?node=3486&offer=80951666"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "published"
    assert body["funpay_offer_id"] == 80951666
    assert body["funpay_node_id"] == 3486
    assert body["offer_state"] == "inactive"
    assert client.get(f"/api/drafts/{ready_draft['id']}").json()["status"] == "published"


def test_confirm_without_key_is_marked_unverified(client, manual_task, monkeypatch):
    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", None)

    response = client.post(f"/api/publications/{manual_task['id']}/confirm", json={"offer": "5"})

    assert response.status_code == 200
    assert "не перевірено" in response.json()["error_message"]


def test_manual_task_can_be_cancelled(client, manual_task):
    response = client.patch(f"/api/publications/{manual_task['id']}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


def test_uncertain_copy_requires_own_offer_and_exact_manual_verification(
    client, manual_task, api_session_factory
):
    with api_session_factory() as db:
        publication = db.get(Publication, manual_task["id"])
        publication.status = "failed"
        publication.error_message = f"{UNCERTAIN_PUBLISH_MARKER} verify manually"
        db.commit()

        own_offer = OwnOffer(
            offer_id=80951666,
            summary="Акаунт рівня 60",
            amount="2",
            price=Decimal("12.50"),
            is_active=False,
        )
        with pytest.raises(PublicationServiceError, match="не збігаються"):
            confirm_manual_publication(
                db,
                publication.id,
                str(own_offer.offer_id),
                find_offer=lambda *_: own_offer,
                verify_offer=lambda *_: False,
            )

        confirmed = confirm_manual_publication(
            db,
            publication.id,
            str(own_offer.offer_id),
            find_offer=lambda *_: own_offer,
            verify_offer=lambda *_: True,
        )
        assert confirmed.status == "published"
        assert confirmed.funpay_offer_id == own_offer.offer_id
        assert "вручну звірено" in confirmed.error_message


def test_uncertain_copy_confirmation_api_requires_full_form_match(
    client, manual_task, api_session_factory, funpay, monkeypatch
):
    with api_session_factory() as db:
        publication = db.get(Publication, manual_task["id"])
        publication.status = "failed"
        publication.error_message = f"{UNCERTAIN_PUBLISH_MARKER} manual check"
        db.commit()

    FakeFunPay.offers = [
        OwnOffer(offer_id=80951667, summary="candidate", amount="2", price=Decimal("12.50"), is_active=True)
    ]
    monkeypatch.setattr("app.api.publications.offer_form_matches_request", lambda *_: False)
    rejected = client.post(
        f"/api/publications/{manual_task['id']}/confirm", json={"offer": "80951667"}
    )
    assert rejected.status_code == 422
    assert "не збігаються" in rejected.json()["detail"]

    monkeypatch.setattr("app.api.publications.offer_form_matches_request", lambda *_: True)
    confirmed = client.post(
        f"/api/publications/{manual_task['id']}/confirm", json={"offer": "80951667"}
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["funpay_offer_id"] == 80951667
