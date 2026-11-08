from decimal import Decimal

import httpx
import pytest

from app.integrations.funpay.offers import (
    FunPayPageError,
    OfferSaveResult,
    OwnOffer,
    parse_offer_form,
)
from app.services.funpay_publisher import (
    PermanentPublishError,
    PublishRequest,
    TransientPublishError,
    build_offer_values,
    publish_offer,
)
from tests.test_funpay_offers import FORM_44


def offer(offer_id, summary, active=True):
    return OwnOffer(
        offer_id=offer_id,
        summary=summary,
        amount="1",
        price=Decimal("1"),
        is_active=active,
    )


class FakeClient:
    def __init__(self, before=(), after=(), save_result=None, error=None):
        self.listings = [list(before), list(after)]
        self.save_result = save_result or OfferSaveResult(True, None, [])
        self.error = error
        self.saved = None

    def offer_edit_url(self, node_id, offer_id=None):
        return f"https://funpay.com/lots/offerEdit?node={node_id}&offer={offer_id}"

    def get_own_offers(self, node_id):
        if self.error:
            raise self.error
        return self.listings.pop(0)

    def get_offer_form(self, node_id):
        return parse_offer_form(FORM_44)

    def save_offer(self, form, values, node_id):
        self.saved = values
        return self.save_result


REQUEST = PublishRequest(
    node_id=44,
    title="Акаунт Aion 65 рівня",
    description="Повний доступ",
    price=Decimal("12.50"),
    extra_fields={"server_id": "194", "fields[level]": "65"},
    make_active=False,
)


def test_creates_offer_and_finds_its_id():
    client = FakeClient(
        before=[offer(1, "Other offer")],
        after=[offer(1, "Other offer"), offer(80950698, "Акаунт  Aion 65 рівня")],
    )

    result = publish_offer(client, REQUEST)

    assert result.offer_id == 80950698
    assert result.reused is False
    assert result.url.endswith("offer=80950698")

    values = client.saved
    assert values["fields[summary][ru]"] == "Акаунт Aion 65 рівня"
    # Empty English texts fall back to the main ones.
    assert values["fields[summary][en]"] == "Акаунт Aion 65 рівня"
    assert values["fields[desc][en]"] == "Повний доступ"
    assert values["price"] == "12.50"
    assert values["amount"] == "1"
    assert values["active"] is False
    assert values["server_id"] == "194"
    assert values["fields[level]"] == "65"


def test_existing_offer_with_same_title_is_reused():
    client = FakeClient(before=[offer(77, "акаунт aion 65 рівня")])

    result = publish_offer(client, REQUEST)

    assert result.offer_id == 77
    assert result.reused is True
    assert client.saved is None


def test_field_errors_use_form_labels():
    client = FakeClient(
        save_result=OfferSaveResult(
            False,
            "Заповніть усі поля.",
            [("side_id", "Заповніть це поле.")],
        )
    )

    with pytest.raises(PermanentPublishError) as error:
        publish_offer(client, REQUEST)

    assert error.value.message == "Заповніть усі поля. Сторона: Заповніть це поле."


def test_saved_but_not_found_is_not_retried():
    client = FakeClient(before=[], after=[])

    with pytest.raises(PermanentPublishError, match="не знайдено"):
        publish_offer(client, REQUEST)


def test_unknown_extra_field_is_rejected():
    request = PublishRequest(
        node_id=44,
        title="T",
        description="D",
        price=Decimal("1"),
        extra_fields={"fields[unknown]": "x"},
    )

    with pytest.raises(PermanentPublishError, match="fields\\[unknown\\]"):
        publish_offer(FakeClient(), request)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (httpx.ConnectTimeout("timeout"), TransientPublishError),
        (
            httpx.HTTPStatusError(
                "err",
                request=httpx.Request("GET", "https://funpay.com"),
                response=httpx.Response(502),
            ),
            TransientPublishError,
        ),
        (
            httpx.HTTPStatusError(
                "err",
                request=httpx.Request("GET", "https://funpay.com"),
                response=httpx.Response(403),
            ),
            PermanentPublishError,
        ),
        (FunPayPageError("Доступ заборонено"), PermanentPublishError),
    ],
)
def test_errors_are_classified(error, expected):
    with pytest.raises(expected):
        publish_offer(FakeClient(error=error), REQUEST)


def test_offer_linked_to_another_draft_is_not_reused():
    request = PublishRequest(
        node_id=44,
        title="Акаунт Aion 65 рівня",
        description="Повний доступ",
        price=Decimal("12.50"),
        linked_offer_ids=frozenset({77}),
    )
    client = FakeClient(
        before=[offer(77, "Акаунт Aion 65 рівня")],
        after=[offer(77, "Акаунт Aion 65 рівня"), offer(78, "Акаунт Aion 65 рівня")],
    )

    result = publish_offer(client, request)

    assert result.offer_id == 78
    assert result.reused is False
    assert client.saved is not None


def test_wrong_offer_state_is_reported():
    client = FakeClient(after=[offer(80950698, "Акаунт Aion 65 рівня", active=True)])

    # REQUEST asks for an inactive offer.
    result = publish_offer(client, REQUEST)

    assert result.warning is not None
    assert "неактивним" in result.warning


def test_matching_state_has_no_warning():
    client = FakeClient(after=[offer(1, "Акаунт Aion 65 рівня", active=False)])

    assert publish_offer(client, REQUEST).warning is None

def test_build_offer_values_preserves_source_data():
    form = parse_offer_form(FORM_44)
    request = PublishRequest(
        node_id=44,
        title="Новий заголовок",
        description="Новий опис",
        price=Decimal("15.50"),
        title_en="New title",
        description_en="New description",
        payment_msg="Повідомлення після оплати",
        payment_msg_en="Payment message",
        images="image-data",
        amount=7,
        extra_fields={"server_id": "194", "fields[level]": "65"},
    )

    values = build_offer_values(form, request)

    assert values["fields[summary][ru]"] == "Новий заголовок"
    assert values["fields[summary][en]"] == "New title"
    assert values["fields[desc][ru]"] == "Новий опис"
    assert values["fields[desc][en]"] == "New description"
    assert values["fields[payment_msg][ru]"] == "Повідомлення після оплати"
    assert values["fields[payment_msg][en]"] == "Payment message"
    assert values["fields[images]"] == "image-data"
    assert values["price"] == "15.50"
    assert values["amount"] == "7"
    assert values["auto_delivery"] is False


def test_build_offer_values_preserves_auto_delivery_state():
    form = parse_offer_form(FORM_44)
    request = PublishRequest(
        node_id=44,
        title="Заголовок",
        description="Опис",
        price=Decimal("10"),
        auto_delivery_enabled=True,
        auto_delivery_items=("Ключ-1", "Ключ-2"),
    )

    values = build_offer_values(form, request)

    assert values["auto_delivery"] is True
    assert values["secrets"] == "Ключ-1\nКлюч-2"
    assert "amount" not in values
