from decimal import Decimal

import pytest

from app.api import deps
from app.db.models import ListingDraft, Publication
from app.integrations.funpay.offers import OfferSaveResult, OwnOffer, parse_offer_form
from app.services.funpay_offers import (
    OfferChanges,
    delete_offer,
    sync_offer_states,
    update_offer,
)
from app.services.funpay_publisher import PermanentPublishError
from tests.conftest import create_draft
from tests.test_funpay_offers import FORM_44


def own(offer_id, price="12.5", amount="1", active=True):
    return OwnOffer(
        offer_id=offer_id,
        summary="Лот",
        amount=amount,
        price=Decimal(price),
        is_active=active,
    )


def existing_form(offer_id=80951666, auto_delivery=False):
    html = FORM_44.replace('name="offer_id" value="0"', f'name="offer_id" value="{offer_id}"')
    if auto_delivery:
        html = html.replace('name="auto_delivery"', 'name="auto_delivery" checked')
    return parse_offer_form(html)


class FakeClient:
    def __init__(self, offers_after=(), form=None, save_result=None, offer_lists=None):
        self.offers_after = list(offers_after)
        self.offer_lists = [list(items) for items in offer_lists] if offer_lists is not None else None
        self.form = form or existing_form()
        self.save_result = save_result or OfferSaveResult(True, None, [])
        self.saved = None
        self.requested_nodes = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get_offer_form(self, node_id, offer_id=None):
        return self.form

    def save_offer(self, form, values, node_id):
        self.saved = form.to_post_data(values)
        return self.save_result

    def get_own_offers(self, node_id):
        self.requested_nodes.append(node_id)
        if self.offer_lists is not None:
            return self.offer_lists.pop(0) if self.offer_lists else []
        return self.offers_after

    def probe_offer(self, offer_id):
        return 404, "<title>Offer not found / FunPay</title>"


def test_update_offer_changes_and_verifies():
    client = FakeClient(offers_after=[own(80951666, price="2", amount="3", active=False)])

    offer = update_offer(
        client, 44, 80951666, OfferChanges(price=Decimal("2"), amount=3, active=False)
    )

    assert offer.price == Decimal("2")
    assert client.saved["offer_id"] == "80951666"
    assert client.saved["price"] == "2"
    assert client.saved["amount"] == "3"
    assert "active" not in client.saved
    assert "deleted" not in client.saved or client.saved["deleted"] == ""


def test_update_offer_detects_mismatch():
    client = FakeClient(offers_after=[own(80951666, price="1")])

    with pytest.raises(PermanentPublishError, match="інші значення"):
        update_offer(client, 44, 80951666, OfferChanges(price=Decimal("2")))


def test_update_refuses_amount_with_auto_delivery():
    client = FakeClient(form=existing_form(auto_delivery=True))

    with pytest.raises(PermanentPublishError, match="автовидача"):
        update_offer(client, 44, 80951666, OfferChanges(amount=5))


def test_form_of_another_offer_is_rejected():
    client = FakeClient(form=existing_form(offer_id=0))

    with pytest.raises(PermanentPublishError, match="не відкрив форму"):
        update_offer(client, 44, 80951666, OfferChanges(price=Decimal("2")))


def test_delete_offer_sends_deleted_flag_and_verifies():
    client = FakeClient(offer_lists=[[own(80951666)], []])

    delete_offer(client, 44, 80951666)

    assert client.saved["deleted"] == "1"
    assert client.saved["offer_id"] == "80951666"


def test_delete_offer_that_is_still_listed_fails():
    client = FakeClient(offer_lists=[[own(80951666)], [own(80951666)]])

    with pytest.raises(PermanentPublishError, match="досі є"):
        delete_offer(client, 44, 80951666)


def test_delete_offer_is_idempotent_when_funpay_confirms_it_is_already_gone():
    client = FakeClient(offer_lists=[[]])

    delete_offer(client, 44, 80951666)

    assert client.saved is None


@pytest.fixture
def published(client, product, api_session_factory):
    draft = create_draft(client, product)
    client.patch(f"/api/drafts/{draft['id']}/status", json={"status": "ready"})

    with api_session_factory() as db:
        db.get(ListingDraft, draft["id"]).status = "published"
        publication = Publication(
            draft_id=draft["id"],
            status="published",
            funpay_offer_id=80951666,
            funpay_node_id=3486,
            offer_state="active",
        )
        db.add(publication)
        db.commit()
        return {"publication": publication.id, "draft": draft["id"]}


def test_sync_offer_states(api_session_factory, published):
    client = FakeClient(offers_after=[own(80951666, price="7", amount="4", active=False)])

    with api_session_factory() as db:
        result = sync_offer_states(db, client)
        publication = db.get(Publication, published["publication"])

        assert result.checked == 1
        assert result.inactive == 1
        assert publication.offer_state == "inactive"
        assert publication.offer_price == Decimal("7")
        assert publication.offer_amount == "4"
        assert publication.offer_checked_at is not None

    client = FakeClient(offers_after=[])
    with api_session_factory() as db:
        assert sync_offer_states(db, client).missing == 1
    assert client.requested_nodes == [3486]


@pytest.fixture
def fake_funpay(monkeypatch):
    holder = {}

    def factory(key):
        return holder["client"]

    monkeypatch.setattr(deps.settings, "FUNPAY_GOLDEN_KEY", "key")
    monkeypatch.setattr(deps, "FunPayClient", factory)
    return holder


def test_api_update_offer_updates_draft(client, published, fake_funpay):
    fake_funpay["client"] = FakeClient(offers_after=[own(80951666, price="9.5", amount="2")])

    response = client.patch(
        f"/api/publications/{published['publication']}/offer",
        json={"price": "9.5", "amount": 2},
    )

    assert response.status_code == 200, response.text
    assert response.json()["offer_price"] == "9.50"
    assert response.json()["offer_amount"] == "2"

    draft = client.get(f"/api/drafts/{published['draft']}").json()
    assert Decimal(draft["price"]) == Decimal("9.5")
    assert draft["amount"] == 2


def test_api_update_requires_changes(client, published, fake_funpay):
    response = client.patch(f"/api/publications/{published['publication']}/offer", json={})
    assert response.status_code == 422


def test_api_update_reports_funpay_error(client, published, fake_funpay):
    fake_funpay["client"] = FakeClient(
        save_result=OfferSaveResult(False, "Заповніть усі поля.", [["price", "Вкажіть ціну."]])
    )

    response = client.patch(
        f"/api/publications/{published['publication']}/offer", json={"price": "1"}
    )

    assert response.status_code == 502
    assert "Ціна за 1 шт.: Вкажіть ціну." in response.json()["detail"]


def test_api_delete_offer_allows_publishing_again(client, published, fake_funpay):
    fake_funpay["client"] = FakeClient(offers_after=[])

    response = client.delete(f"/api/publications/{published['publication']}/offer")

    assert response.status_code == 200
    assert response.json()["offer_state"] == "deleted"
    assert client.get(f"/api/drafts/{published['draft']}").json()["status"] == "ready"

    again = client.delete(f"/api/publications/{published['publication']}/offer")
    assert again.status_code == 409

    queued = client.post("/api/publications", json={"draft_id": published["draft"]})
    assert queued.status_code == 201


def test_update_refuses_amount_in_category_without_quantity():
    from dataclasses import replace
    form = existing_form()
    form = replace(form, fields=[f for f in form.fields if f.name != "amount"])
    client = FakeClient(form=form)
    with pytest.raises(PermanentPublishError, match="немає кількості"):
        update_offer(client, 44, 80951666, OfferChanges(amount=5))
    assert client.saved is None
