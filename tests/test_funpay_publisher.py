from decimal import Decimal

import httpx
import pytest

from app.integrations.funpay.offers import (
    FunPayPageError,
    FunPayTransientPageError,
    OfferForm,
    OfferFormField,
    OfferSaveResult,
    OwnOffer,
    parse_offer_form,
)
from app.services.funpay_publisher import (
    PermanentPublishError,
    PublishError,
    PublishRequest,
    TransientPublishError,
    UncertainPublishError,
    build_offer_values,
    funpay_errors,
    offer_form_matches_request,
    publish_offer,
)
from dataclasses import replace
from types import SimpleNamespace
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
        return self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]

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


def test_funpay_cookie_consent_interstitial_is_transient():
    with pytest.raises(TransientPublishError):
        with funpay_errors():
            raise FunPayTransientPageError("Cookie consent page")


@pytest.mark.parametrize(
    ("error", "expected", "diagnostic"),
    [
        (
            FunPayPageError("На сторінці FunPay немає форми лота."),
            "На сторінці FunPay немає форми лота.",
            "FunPay error (FunPayPageError).",
        ),
        (
            httpx.HTTPStatusError(
                "err",
                request=httpx.Request("GET", "https://funpay.com"),
                response=httpx.Response(502),
            ),
            "FunPay відповів HTTP 502.",
            "FunPay returned HTTP 502.",
        ),
        (
            httpx.ConnectTimeout("timeout"),
            "Немає зв'язку з FunPay: ConnectTimeout.",
            "FunPay transport error (ConnectTimeout).",
        ),
    ],
)
def test_localized_funpay_errors_keep_user_message_and_english_diagnostic(
    error, expected, diagnostic
):
    with pytest.raises(PublishError) as wrapped:
        with funpay_errors():
            raise error

    assert wrapped.value.message == expected
    assert wrapped.value.diagnostic_detail() == diagnostic
    assert wrapped.value.__cause__ is error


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


def test_uncertain_source_copy_does_not_bind_old_signature_match():
    request = replace(
        REQUEST,
        source_offer_id=900,
        amount=1,
        allow_create=False,
        known_existing_offer_ids=frozenset({77}),
    )
    client = FakeClient(before=[replace(offer(77, REQUEST.title), price=REQUEST.price)])

    with pytest.raises(UncertainPublishError, match="ручна звірка"):
        publish_offer(client, request)
    assert client.saved is None


def test_uncertain_regular_publication_does_not_bind_preexisting_matching_offer():
    request = replace(
        REQUEST,
        allow_create=False,
        known_existing_offer_ids=frozenset({77}),
    )
    client = FakeClient(before=[replace(offer(77, REQUEST.title), price=REQUEST.price)])

    with pytest.raises(UncertainPublishError):
        publish_offer(client, request)
    assert client.saved is None


def test_uncertain_source_copy_binds_unique_new_fully_verified_offer():
    request = replace(
        REQUEST,
        source_offer_id=900,
        amount=1,
        allow_create=False,
        known_existing_offer_ids=frozenset({77}),
    )
    client = CandidateFormClient(
        _candidate_form(request, active=request.make_active),
        before=[replace(offer(78, REQUEST.title), price=REQUEST.price)],
    )

    result = publish_offer(client, request)

    assert result.offer_id == 78
    assert result.reused is True
    assert client.saved is None


def test_uncertain_copy_falls_back_to_public_owner_verified_offer_when_edit_form_fails():
    request = replace(
        _verified_request(), source_offer_id=900, amount=1, allow_create=False,
        known_existing_offer_ids=frozenset({77}),
    )

    class PubliclyVerifiableClient(CandidateFormClient):
        def get_offer_form(self, node_id, offer_id=None):
            raise FunPayPageError("edit form unavailable")

        def probe_offer(self, offer_id):
            return 200, (
                '<div class="product-page product-page-with-chat"><div '
                'data-offer="lot:78" data-seller="123"></div>'
                '<div class="param-list"><div class="param-item">'
                '<h5>Докладний опис:</h5><div>Повний доступ</div>'
                '</div></div></div>'
            )

        def get_account_info(self):
            return SimpleNamespace(user_id=123)

    client = PubliclyVerifiableClient(
        _candidate_form(request),
        before=[replace(offer(78, request.title, active=True), price=request.price)],
    )

    result = publish_offer(client, request)

    assert result.offer_id == 78
    assert result.reused is True
    assert client.saved is None


def _verified_request(**changes):
    return replace(
        REQUEST,
        payment_msg="Після оплати надішліть ID",
        payment_msg_en="Send ID after payment",
        images=None,
        amount=1,
        make_active=True,
        **changes,
    )


def _candidate_form(request, offer_id=78, node_id=44, active=True):
    fields = [
        OfferFormField("fields[summary][ru]", "text", value=request.title),
        OfferFormField("fields[summary][en]", "text", value=request.title_en or request.title),
        OfferFormField("fields[desc][ru]", "textarea", value=request.description),
        OfferFormField("fields[desc][en]", "textarea", value=request.description_en or request.description),
        OfferFormField("fields[payment_msg][ru]", "textarea", value=request.payment_msg or ""),
        OfferFormField("fields[payment_msg][en]", "textarea", value=request.payment_msg_en or ""),
        OfferFormField("fields[images]", "text", value=request.images or ""),
        OfferFormField("price", "number", value=format(request.price, "f")),
        OfferFormField("amount", "number", value=str(request.amount or 1)),
        OfferFormField("active", "checkbox", checked=active),
        OfferFormField("auto_delivery", "checkbox", checked=False),
        OfferFormField("server_id", "select", value="194", options=[("194", "194")]),
        OfferFormField("fields[level]", "text", value="65"),
    ]
    return OfferForm(
        action="https://funpay.com/lots/offerSave",
        hidden={"offer_id": str(offer_id), "node_id": str(node_id)},
        fields=fields,
    )


class CandidateFormClient(FakeClient):
    def __init__(self, form, **kwargs):
        super().__init__(**kwargs)
        self.candidate_form = form

    def get_offer_form(self, node_id, offer_id=None):
        return self.candidate_form


def test_candidate_form_with_all_expected_values_passes_verification():
    request = _verified_request()
    candidate = replace(offer(78, request.title, active=True), price=request.price)

    assert offer_form_matches_request(
        CandidateFormClient(_candidate_form(request)), candidate, request
    ) is True


@pytest.mark.parametrize(
    ("form_changes", "offer_changes"),
    [
        ({"node_id": 45}, {}),
        ({"offer_id": 79}, {}),
        ({"active": False}, {"is_active": False}),
    ],
    ids=["wrong-node-id", "wrong-offer-id", "inactive-when-active-expected"],
)
def test_candidate_form_identity_and_active_state_must_match(form_changes, offer_changes):
    request = _verified_request()
    candidate = replace(offer(78, request.title, active=True), **offer_changes, price=request.price)

    assert offer_form_matches_request(
        CandidateFormClient(_candidate_form(request, **form_changes)), candidate, request
    ) is False


def test_candidate_form_payment_message_must_match():
    request = _verified_request()
    form = _candidate_form(request)
    form.get("fields[payment_msg][ru]").value = "інше повідомлення"

    assert offer_form_matches_request(
        CandidateFormClient(form), offer(78, request.title, active=True), request
    ) is False


def test_candidate_form_extra_parameter_must_match():
    request = _verified_request()
    form = _candidate_form(request)
    form.get("server_id").value = "195"

    assert offer_form_matches_request(
        CandidateFormClient(form), offer(78, request.title, active=True), request
    ) is False


@pytest.mark.parametrize(
    ("reserved_name", "value"),
    [("price", "0.01"), ("active", False)],
)
def test_extra_fields_cannot_override_reserved_fields(reserved_name, value):
    request = _verified_request(
        extra_fields={**REQUEST.extra_fields, reserved_name: value}
    )

    assert offer_form_matches_request(
        CandidateFormClient(_candidate_form(request)),
        offer(78, request.title, active=True),
        request,
    ) is False


def test_regular_category_extra_field_is_still_verified():
    request = _verified_request()

    assert offer_form_matches_request(
        CandidateFormClient(_candidate_form(request)),
        offer(78, request.title, active=True),
        request,
    ) is True


def test_candidate_form_must_not_have_copied_competitor_images():
    request = _verified_request()
    form = _candidate_form(request)
    form.get("fields[images]").value = "competitor-image-id"

    assert offer_form_matches_request(
        CandidateFormClient(form), offer(78, request.title, active=True), request
    ) is False


def test_candidate_form_auto_delivery_content_must_match():
    request = _verified_request(
        auto_delivery_enabled=True,
        auto_delivery_items=("secret one", "secret two"),
    )
    form = _candidate_form(request)
    form.get("auto_delivery").checked = True
    form.fields.append(
        OfferFormField("secrets", "textarea", value="secret one\nwrong secret")
    )

    assert offer_form_matches_request(
        CandidateFormClient(form), offer(78, request.title, active=True), request
    ) is False


def test_uncertain_result_with_mismatching_candidate_remains_unresolved():
    request = replace(
        _verified_request(),
        source_offer_id=900,
        amount=1,
        allow_create=False,
        known_existing_offer_ids=frozenset({77}),
    )
    candidate = replace(offer(78, request.title, active=True), price=request.price)
    form = _candidate_form(request)
    form.get("fields[payment_msg][ru]").value = "інше повідомлення"
    client = CandidateFormClient(form, before=[candidate])

    with pytest.raises(UncertainPublishError, match="ручна звірка"):
        publish_offer(client, request)

    assert client.saved is None


def test_initial_source_copy_will_not_reuse_old_same_title_lot():
    request = replace(
        REQUEST,
        source_offer_id=900,
        amount=1,
        known_existing_offer_ids=frozenset({77}),
    )
    client = FakeClient(before=[offer(77, REQUEST.title)])

    with pytest.raises(PermanentPublishError, match="перевір його вручну"):
        publish_offer(client, request, before_save=lambda _: None)
    assert client.saved is None


def test_uncertain_post_timeout_keeps_retries_in_reconciliation_only():
    class TimeoutClient(FakeClient):
        def save_offer(self, form, values, node_id):
            raise httpx.ConnectTimeout("request may have reached FunPay")

    first = TimeoutClient(before=[], after=[])
    request = replace(REQUEST, source_offer_id=900, amount=1)
    snapshot = []

    with pytest.raises(UncertainPublishError):
        publish_offer(
            first,
            request,
            before_save=lambda offers: snapshot.extend(o.offer_id for o in offers),
        )

    retry = FakeClient(before=[], after=[])
    retry_request = replace(
        request,
        allow_create=False,
        known_existing_offer_ids=frozenset(snapshot),
    )
    with pytest.raises(UncertainPublishError):
        publish_offer(retry, retry_request)
    assert retry.saved is None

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


def test_new_offer_found_when_funpay_appends_params_to_title():
    # FunPay shows "<title>, <param>, <param>" in the own-offers list.
    client = FakeClient(
        before=[],
        after=[offer(81908215, "Акаунт Aion 65 рівня, 194, 65")],
    )
    assert publish_offer(client, REQUEST).offer_id == 81908215


def test_reuse_needs_appended_parts_to_be_own_param_values():
    client = FakeClient(before=[offer(77, "Акаунт Aion 65 рівня, Інший сервер")],
                        after=[offer(77, "Акаунт Aion 65 рівня, Інший сервер"), offer(78, REQUEST.title)])
    result = publish_offer(client, REQUEST)
    assert result.offer_id == 78 and result.reused is False
    # A different title that merely starts the same way is never matched.
    client = FakeClient(before=[offer(77, "Акаунт Aion 65 рівня з бонусом")], after=[])
    with pytest.raises(UncertainPublishError):
        publish_offer(client, REQUEST)


def test_source_copy_binds_new_offer_shown_with_appended_params():
    request = replace(REQUEST, source_offer_id=900, amount=1, allow_create=False,
                      known_existing_offer_ids=frozenset())
    client = CandidateFormClient(
        _candidate_form(request, active=request.make_active),
        before=[replace(offer(78, REQUEST.title + ", Акции, Через Supercell Store"),
                        price=REQUEST.price)],
    )
    assert publish_offer(client, request).offer_id == 78


def test_source_copy_refuses_when_same_title_with_params_already_exists():
    request = replace(REQUEST, source_offer_id=900, amount=1)
    client = FakeClient(before=[offer(5, REQUEST.title + ", Акции")])
    with pytest.raises(PermanentPublishError, match="вже існує"):
        publish_offer(client, request, before_save=lambda offers: None)


def test_category_without_auto_delivery_field_still_verifies():
    request = _verified_request()
    form = _candidate_form(request)
    form = replace(form, fields=[f for f in form.fields if f.name != "auto_delivery"])
    assert offer_form_matches_request(CandidateFormClient(form), offer(78, request.title), request)
    wants_auto = replace(request, auto_delivery_enabled=True, auto_delivery_items=("code",))
    assert not offer_form_matches_request(CandidateFormClient(form), offer(78, request.title), wants_auto)


def test_category_without_amount_field_posts_no_amount_and_still_verifies():
    request = replace(_verified_request(source_offer_id=900), amount=None)
    form = _candidate_form(request)
    form = replace(form, fields=[f for f in form.fields if f.name != "amount"])
    values = build_offer_values(form, request)
    assert "amount" not in values
    assert offer_form_matches_request(CandidateFormClient(form), offer(78, request.title), request)


def test_saved_photos_match_regardless_of_order_and_spaces():
    request = replace(_verified_request(), images="111,222")
    form = _candidate_form(request)
    form = replace(form, fields=[
        replace(f, value=" 222 , 111 ") if f.name == "fields[images]" else f for f in form.fields])
    assert offer_form_matches_request(CandidateFormClient(form), offer(78, request.title), request)
    # Different photos never match.
    other = replace(form, fields=[
        replace(f, value="111,333") if f.name == "fields[images]" else f for f in form.fields])
    assert not offer_form_matches_request(CandidateFormClient(other), offer(78, request.title), request)



def test_a_lot_listed_a_few_seconds_late_is_not_uncertain(monkeypatch):
    from app.services import funpay_publisher

    monkeypatch.setattr(funpay_publisher, "RECONCILE_RETRY_DELAYS", (0.0, 0.0, 0.0))
    new = offer(78, REQUEST.title)
    # Right after the save the list is unchanged; the lot appears on the 2nd re-read.
    client = FakeClient(before=[], after=[])
    client.listings = [[], [], [], [new]]
    result = publish_offer(client, REQUEST)
    assert result.offer_id == 78
