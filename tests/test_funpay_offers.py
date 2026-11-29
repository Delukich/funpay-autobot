import json
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from app.integrations.funpay.client import FunPayClient
from app.integrations.funpay.offers import (
    FunPayPageError,
    OfferForm,
    OfferSaveResult,
    parse_offer_form,
    parse_own_offers,
)


# Real form of "Aion (EU, NA) → Аккаунты" (node 44), CSRF token replaced.
FORM_44 = (Path(__file__).parent / "fixtures" / "funpay_offer_form_44.html").read_text(
    encoding="utf-8"
)

# Markup copied from /lots/3486/trade with one inactive own offer.
OWN_OFFERS = """
<div class="tc table-hover table-clickable">
<a href="https://funpay.com/uk/lots/offerEdit?node=3486&amp;offer=80950698" class="tc-item warning" data-offer="80950698">
  <div class="tc-desc"> <div class="tc-desc-text">Тестовое предложение (неактивно)</div> </div>
  <div class="tc-amount hidden-xxs">1</div>
  <div class="tc-price" data-s="100"> <div>100.00 <span class="unit">€</span></div> </div>
</a>
<a href="https://funpay.com/uk/lots/offerEdit?node=3486&amp;offer=80950700" class="tc-item" data-offer="80950700">
  <div class="tc-desc"> <div class="tc-desc-text">Active offer</div> </div>
  <div class="tc-amount hidden-xxs">5</div>
  <div class="tc-price" data-s="12.5"> <div>12.50 <span class="unit">€</span></div> </div>
</a>
</div>
"""


def test_parse_offer_form_fields():
    form = parse_offer_form(FORM_44)

    assert form.action == "https://funpay.com/uk/lots/offerSave"
    assert form.hidden["csrf_token"] == "test-csrf"
    assert form.hidden["node_id"] == "44"
    assert form.hidden["offer_id"] == "0"
    assert form.currency == "€"

    assert [item.name for item in form.extra_fields] == [
        "server_id",
        "side_id",
        "fields[level]",
        "fields[class]",
    ]

    server = form.get("server_id")
    assert server.kind == "select"
    assert server.label == "Сервер"
    assert ("194", "(DE) Odin") in server.options

    assert form.get("fields[summary][en]").label == "Short description"
    assert form.get("fields[desc][ru]").kind == "textarea"
    assert form.get("active").checked is True
    assert form.get("auto_delivery").checked is False


def test_parse_offer_form_normalizes_trusted_action():
    html = (
        '<form action="HTTPS://FUNPAY.COM:443/uk/lots/offerSave">'
        '<input type="hidden" name="csrf_token" value="test-csrf">'
        "</form>"
    )

    assert parse_offer_form(html).action == "https://funpay.com/uk/lots/offerSave"


@pytest.mark.parametrize(
    "action",
    [
        "https://attacker.example/uk/lots/offerSave",
        "http://funpay.com/uk/lots/offerSave",
        "//attacker.example/uk/lots/offerSave",
        "https://user:password@funpay.com/uk/lots/offerSave",
        "https://funpay.com:444/uk/lots/offerSave",
        "https://funpay.com/other/lots/offerSave",
        "https://funpay.com:invalid/uk/lots/offerSave",
        "https://funpay.com/uk/lots/offerSave/",
        "https://funpay.com/uk/lots/offerSave#fragment",
        "https://funpay.com/uk/lots/offerSave#",
        "https://funpay.com/uk/lots/offerSave?source=listing",
        "https://funpay.com/uk/lots/offerSave?",
    ],
)
def test_parse_offer_form_rejects_untrusted_action(action):
    html = (
        f'<form action="{action}">'
        '<input type="hidden" name="csrf_token" value="test-csrf">'
        "</form>"
    )

    with pytest.raises(FunPayPageError):
        parse_offer_form(html)


@pytest.mark.parametrize(
    "action",
    [
        "https://funpay.com/uk%2Flots/offerSave",
        "https://funpay.com/uk/lots%2FofferSave",
        "https://funpay.com/uk/lots/%2e/offerSave",
        "https://funpay.com/uk/lots/offer%53ave",
    ],
)
def test_parse_offer_form_rejects_encoded_path_variants(action):
    html = (
        f'<form action="{action}">'
        '<input type="hidden" name="csrf_token" value="test-csrf">'
        "</form>"
    )

    with pytest.raises(FunPayPageError):
        parse_offer_form(html)


def test_post_data_applies_values_and_checkboxes():
    form = parse_offer_form(FORM_44)

    data = form.to_post_data(
        {
            "fields[summary][ru]": "Заголовок",
            "price": "12.5",
            "server_id": "194",
            "active": False,
        }
    )

    assert data["csrf_token"] == "test-csrf"
    assert data["fields[summary][ru]"] == "Заголовок"
    assert data["fields[summary][en]"] == ""
    assert data["price"] == "12.5"
    assert data["server_id"] == "194"
    # Unchecked checkboxes are not submitted, like in a browser.
    assert "active" not in data
    assert "auto_delivery" not in data

    assert form.to_post_data({})["active"] == "on"


def test_form_errors():
    with pytest.raises(FunPayPageError, match="заборонив"):
        parse_offer_form('<p class="lead">Доступ заборонено.</p>')

    with pytest.raises(FunPayPageError):
        parse_offer_form("<html></html>")


def test_parse_own_offers():
    offers = parse_own_offers(OWN_OFFERS)

    assert [offer.offer_id for offer in offers] == [80950698, 80950700]
    assert offers[0].summary == "Тестовое предложение (неактивно)"
    assert offers[0].is_active is False
    assert offers[0].price == Decimal("100")
    assert offers[1].is_active is True
    assert offers[1].amount == "5"


def test_save_result_from_json():
    ok = OfferSaveResult.from_json(
        {"done": True, "error": False, "errors": [], "url": "https://funpay.com/uk/lots/3486/trade"}
    )
    assert ok.done is True
    assert ok.error is None

    failed = OfferSaveResult.from_json(
        {
            "done": False,
            "error": "Заповніть усі поля.",
            "errors": [["fields[summary][en]", "Заповніть це поле."]],
            "url": False,
        }
    )
    assert failed.done is False
    assert failed.errors == [("fields[summary][en]", "Заповніть це поле.")]

    with pytest.raises(FunPayPageError):
        OfferSaveResult.from_json(["unexpected"])


def test_client_saves_offer_in_one_session():
    requests = []

    def handler(request: httpx.Request):
        requests.append(request)

        if request.method == "GET" and request.url.path == "/lots/offerEdit":
            return httpx.Response(
                200,
                text=FORM_44,
                headers={"set-cookie": "PHPSESSID=session-1; path=/"},
            )

        if request.method == "POST":
            return httpx.Response(
                200,
                json={"done": True, "error": False, "errors": [], "url": "x"},
            )

        if request.url.path == "/lots/44/trade":
            return httpx.Response(200, text=OWN_OFFERS)

        return httpx.Response(404)

    with FunPayClient("key", transport=httpx.MockTransport(handler)) as client:
        form = client.get_offer_form(44)
        result = client.save_offer(form, {"price": "3"}, node_id=44)
        offers = client.get_own_offers(44)

    assert result.done is True
    assert len(offers) == 2

    post = requests[1]
    assert post.url == httpx.URL("https://funpay.com/uk/lots/offerSave")
    assert post.headers["X-Requested-With"] == "XMLHttpRequest"
    assert "PHPSESSID=session-1" in post.headers["cookie"]
    assert "golden_key=key" in post.headers["cookie"]

    body = parse_qs(post.content.decode())
    assert body["price"] == ["3"]
    assert body["csrf_token"] == ["test-csrf"]


def test_client_rejects_non_json_save_response():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, text=FORM_44)
        return httpx.Response(200, text="<html>maintenance</html>")

    with FunPayClient("key", transport=httpx.MockTransport(handler)) as client:
        form = client.get_offer_form(44)
        with pytest.raises(FunPayPageError):
            client.save_offer(form, {}, node_id=44)


@pytest.mark.parametrize(
    "action",
    [
        "https://attacker.example/uk/lots/offerSave",
        "http://funpay.com/uk/lots/offerSave",
        "//attacker.example/uk/lots/offerSave",
        "https://user:password@funpay.com/uk/lots/offerSave",
        "https://funpay.com:444/uk/lots/offerSave",
        "https://funpay.com/other/lots/offerSave",
        "https://funpay.com:invalid/uk/lots/offerSave",
        "https://funpay.com/uk/lots/offerSave/",
        "https://funpay.com/uk/lots/offerSave#fragment",
        "https://funpay.com/uk/lots/offerSave#",
        "https://funpay.com/uk/lots/offerSave?source=listing",
        "https://funpay.com/uk/lots/offerSave?",
        "https://funpay.com/uk%2Flots/offerSave",
        "https://funpay.com/uk/lots%2FofferSave",
        "https://funpay.com/uk/lots/%2e/offerSave",
        "https://funpay.com/uk/lots/offer%53ave",
    ],
)
def test_client_does_not_post_to_rejected_offer_action(action):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"done": True})

    form = OfferForm(action=action, hidden={"csrf_token": "test-csrf"}, fields=[])
    with FunPayClient("test-key", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(FunPayPageError):
            client.save_offer(form, {}, node_id=44)

    assert requests == []


def test_client_does_not_follow_offer_save_redirect_to_external_host():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            302,
            headers={"Location": "https://attacker.example/collect"},
        )

    with FunPayClient("test-key", transport=httpx.MockTransport(handler)) as client:
        form = parse_offer_form(FORM_44)
        with pytest.raises(httpx.HTTPStatusError):
            client.save_offer(form, {}, node_id=44)

    assert len(requests) == 1
    assert requests[0].url.host == "funpay.com"
    assert "golden_key=test-key" in requests[0].headers["cookie"]


def test_a_page_without_a_form_tells_why():
    from app.integrations.funpay.offers import (
        FunPayTransientPageError,
        page_notice,
        parse_offer_form,
    )

    html = ("<html><head><title>FunPay</title></head><body><header>Меню</header>"
            "<div class='alert'>Ваш акаунт обмежено: створення лотів недоступне.</div></body></html>")
    assert "обмежено" in page_notice(html)
    with pytest.raises(FunPayPageError, match="FunPay пише: «Ваш акаунт обмежено"):
        parse_offer_form(html)
    # No explanation on the page: the plain message stays.
    with pytest.raises(FunPayPageError, match="^На сторінці FunPay немає форми лота.$"):
        parse_offer_form("<html><body>x</body></html>")

    consent = "<html><body>Цей тип файлів cookie необхідний для правильної роботи Сайту.</body></html>"
    with pytest.raises(FunPayTransientPageError, match="сторінку згоди на cookie"):
        parse_offer_form(consent)


def test_a_limit_notice_is_reported_when_the_form_is_missing():
    from app.integrations.funpay.offers import parse_offer_form

    html = "<html><body><div>Ви досягли максимальної кількості активних лотів у цій категорії.</div></body></html>"
    with pytest.raises(FunPayPageError, match="FunPay пише: «Ви досягли максимальної"):
        parse_offer_form(html)
