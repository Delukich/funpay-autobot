from decimal import Decimal

import pytest

from app.integrations.funpay.offers import parse_offer_form
from app.services.funpay_publisher import PublishRequest, build_offer_values
from app.services.templates import validate_template_text
from tests.conftest import create_draft
from tests.test_funpay_offers import FORM_44


TEMPLATE = {
    "name": "Акаунти",
    "title": "{game} {region} — {name}",
    "description": "{description}\nЦіна: {price} {currency}. Категорія: {category}.",
}


@pytest.fixture
def template(client):
    response = client.post("/api/templates", json=TEMPLATE)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.parametrize(
    "text",
    ["{unknown}", "{name", "Ціна {}", "{name.upper}"],
)
def test_invalid_placeholders_are_rejected(text):
    with pytest.raises(ValueError):
        validate_template_text(text)


def test_escaped_braces_are_allowed():
    validate_template_text("{{промо}} {name}")


def test_template_api_validates_and_is_unique(client, template):
    bad = client.post("/api/templates", json={**TEMPLATE, "name": "Інший", "title": "{oops}"})
    assert bad.status_code == 422
    assert "{oops}" in bad.text

    duplicate = client.post("/api/templates", json=TEMPLATE)
    assert duplicate.status_code == 409

    assert client.get("/api/templates").json()[0]["name"] == "Акаунти"


def test_render_template_with_product_and_category(client, template, product):
    rendered = client.post(
        f"/api/templates/{template['id']}/render", json={"product_id": product["id"]}
    ).json()

    # Empty {region} does not leave double spaces.
    assert rendered["title"] == "Abyss of Dungeons — Акаунт рівня 60"
    assert rendered["description"] == (
        "Повний доступ до пошти\nЦіна: 12.50 USD. Категорія: Аккаунты."
    )
    assert rendered["title_en"] is None


def test_draft_from_template(client, template, product):
    draft = create_draft(client, product, template_id=template["id"])
    assert draft["title"] == "Abyss of Dungeons — Акаунт рівня 60"
    assert draft["description"].startswith("Повний доступ до пошти\nЦіна: 12.50")

    # Explicit fields win over the template.
    custom = create_draft(client, product, template_id=template["id"], title="Свій")
    assert custom["title"] == "Свій"

    missing = client.post(
        "/api/drafts", json={"product_id": product["id"], "template_id": 999}
    )
    assert missing.status_code == 404


def test_delete_template(client, template):
    assert client.delete(f"/api/templates/{template['id']}").status_code == 204
    assert client.get("/api/templates").json() == []


def test_draft_auto_delivery_items_are_cleaned(client, product):
    draft = create_draft(client, product, auto_delivery_items="  login1:pass1 \n\n login2:pass2\n")
    assert draft["auto_delivery_items"] == "login1:pass1\nlogin2:pass2"


def test_offer_values_with_auto_delivery():
    form = parse_offer_form(FORM_44)
    request = PublishRequest(
        node_id=44,
        title="T",
        description="D",
        price=Decimal("3"),
        amount=10,
        auto_delivery_items=("login1:pass1", "login2:pass2"),
    )

    values = build_offer_values(form, request)
    data = form.to_post_data(values)

    assert data["auto_delivery"] == "on"
    assert data["secrets"] == "login1:pass1\nlogin2:pass2"
    # FunPay hides the amount with auto-delivery, so it is left untouched.
    assert data["amount"] == ""


def test_offer_values_without_auto_delivery():
    form = parse_offer_form(FORM_44)
    data = form.to_post_data(
        build_offer_values(
            form,
            PublishRequest(node_id=44, title="T", description="D", price=Decimal("3"), amount=4),
        )
    )

    assert "auto_delivery" not in data
    assert data["amount"] == "4"
