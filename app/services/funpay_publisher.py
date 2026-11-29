"""Publishing drafts as FunPay offers ("lots").

Flow (verified against FunPay, see app/integrations/funpay/offers.py):

1. Look for an own offer with the same title in the subcategory. If one
   exists, link it instead of creating a duplicate. This also makes a
   retry safe after a timeout during saving.
2. Load a fresh offer form (CSRF token), fill it and submit it.
3. FunPay does not return the new offer ID, so read the own offers again
   and take the new one with the draft's title. Only then the
   publication counts as successful.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from decimal import Decimal
import re
import time

import httpx

from app.core.errors import ServiceError
from app.integrations.funpay.client import FunPayClient
from app.integrations.funpay.offer_detail import parse_offer_detail
from app.integrations.funpay.offers import (
    FunPayPageError,
    FunPayTransientPageError,
    OfferForm,
    OwnOffer,
)
from app.services import publish_pacing


class PublishError(ServiceError):
    """FunPay refused or failed an operation; the API answers 502."""

    status_code = 502
    retryable = False

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        *,
        log_detail: str | None = None,
    ):
        super().__init__(message, status_code)
        self.log_detail = log_detail

    def diagnostic_detail(self) -> str:
        if self.log_detail:
            return self.log_detail
        if self.__cause__ is not None:
            return str(self.__cause__)
        return type(self).__name__


class PermanentPublishError(PublishError):
    """Retrying will not help: invalid data, access denied, unknown state."""


class TransientPublishError(PublishError):
    """Network or server problem; the task may be retried."""

    retryable = True


UNCERTAIN_PUBLISH_MARKER = "[FUNPAY_RESULT_UNCERTAIN]"
# Pauses (seconds) before re-reading the own-offers list after a save that
# FunPay confirmed but whose lot is not listed yet.
RECONCILE_RETRY_DELAYS = (3.0, 6.0, 12.0)
DESCRIPTION_RETRY_MARKER = "[FUNPAY_DESCRIPTION_RETRY_USED]"
DESCRIPTION_RETRY_READY_MARKER = "[FUNPAY_DESCRIPTION_RETRY_READY]"


def is_english_description_rejection(message: str | None) -> bool:
    """True only for a definitive FunPay validation error on the EN description."""
    text = (message or "").casefold()
    if UNCERTAIN_PUBLISH_MARKER.casefold() in text:
        return False
    return any(marker in text for marker in (
        "detailed description:",
        "english description:",
        "опис англійською:",
        "описание на английском:",
        "fields[desc][en]",
    ))


class UncertainPublishError(PermanentPublishError):
    """The save request may have reached FunPay; never create again blindly."""


@dataclass(frozen=True)
class PublishRequest:
    node_id: int
    title: str
    description: str
    price: Decimal
    title_en: str | None = None
    description_en: str | None = None
    amount: int | None = None
    extra_fields: dict[str, str | bool] = field(default_factory=dict)
    make_active: bool = True
    # Goods for FunPay auto-delivery, one per line; empty = no auto-delivery.
    auto_delivery_items: tuple[str, ...] = ()
    auto_delivery_enabled: bool = False
    payment_msg: str | None = None
    payment_msg_en: str | None = None
    images: str | None = None
    # Offers already linked to other drafts; never reused for this one.
    linked_offer_ids: frozenset[int] = frozenset()
    # Source identity enables stricter idempotency checks for competitor copies.
    source_offer_id: int | None = None
    allow_create: bool = True
    known_existing_offer_ids: frozenset[int] | None = None


@dataclass(frozen=True)
class PublishResult:
    offer_id: int
    url: str
    reused: bool = False
    warning: str | None = None
    is_active: bool | None = None


Publisher = Callable[..., PublishResult]
BeforeSave = Callable[[list[OwnOffer]], None]


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def _request_titles(request: PublishRequest) -> set[str]:
    return {_normalize(request.title), _normalize(request.title_en or request.title)}


def _summary_suffix(summary: str, request: PublishRequest) -> list[str] | None:
    """Parts FunPay appended to our title in the own-offers list, or None.

    The list shows "<title>, <param value>, <param value>" for categories with
    filters (e.g. "Набор ..., Акции, Через Supercell Store"), so an exact title
    comparison misses freshly created lots. [] means an exact match.
    """
    text = _normalize(summary)
    for title in _request_titles(request):
        if text == title:
            return []
        if text.startswith(title + ","):
            return [part.strip() for part in text[len(title) + 1:].split(",")]
    return None


def _summary_matches_loosely(summary: str, request: PublishRequest) -> bool:
    """Title match allowing any appended parameters (callers verify further)."""
    return _summary_suffix(summary, request) is not None


def _summary_matches_strictly(summary: str, request: PublishRequest) -> bool:
    """Title match where appended parts are exactly this request's field values."""
    suffix = _summary_suffix(summary, request)
    if suffix is None:
        return False
    values = {
        _normalize(str(value)) for value in request.extra_fields.values()
        if isinstance(value, str) and value.strip()
    }
    return all(part in values for part in suffix)


def _find_offers(offers: list[OwnOffer], request: PublishRequest) -> list[OwnOffer]:
    title_matches = [
        offer
        for offer in offers
        if _summary_matches_strictly(offer.summary, request)
        and offer.offer_id not in request.linked_offer_ids
    ]
    if request.source_offer_id is None:
        return title_matches
    exact = [
        offer for offer in title_matches
        if offer.price == request.price
        and _parse_offer_amount(offer.amount) == request.amount
    ]
    if exact:
        return exact
    if title_matches:
        raise PermanentPublishError(
            "На FunPay є лот із назвою цього оголошення, але ціна або кількість не збігаються. "
            "Щоб уникнути дубля, автоматичне створення зупинено; перевір лот вручну."
        )
    return []


def _parse_offer_amount(value: str | None) -> int | None:
    if not value:
        return None
    text = value.strip()
    if re.fullmatch(r"\d+", text):
        return int(text)
    if re.fullmatch(r"\d{1,3}(?:[\s'’_\u00a0\u202f]\d{3})+", text) or re.fullmatch(
        r"(?:\d{1,3}(?:,\d{3}){2,}|\d{1,3}(?:\.\d{3}){2,})",
        text,
    ):
        return int(re.sub(r"[\s,.'’_\u00a0\u202f]", "", text))
    return None


def _offer_signature_matches(offer: OwnOffer, request: PublishRequest) -> bool:
    # Only offers absent from the pre-save snapshot get here, and each one is
    # then verified field by field against its saved form.
    return (
        _summary_matches_loosely(offer.summary, request)
        and offer.price == request.price
        and _parse_offer_amount(offer.amount) == request.amount
    )


def _image_ids(value: str | None) -> set[str]:
    return {part.strip() for part in (value or "").split(",") if part.strip()}


def offer_form_matches_request(client: FunPayClient, offer: OwnOffer, request: PublishRequest) -> bool:
    """Confirm an own offer against the saved FunPay form and intended payload."""
    reserved_field_names = {
        "fields[summary][ru]",
        "fields[summary][en]",
        "fields[desc][ru]",
        "fields[desc][en]",
        "fields[payment_msg][ru]",
        "fields[payment_msg][en]",
        "fields[images]",
        "price",
        "active",
        "auto_delivery",
        "secrets",
        "amount",
    }
    if reserved_field_names.intersection(request.extra_fields):
        return False

    form = client.get_offer_form(request.node_id, offer.offer_id)
    if (
        form.hidden.get("offer_id") != str(offer.offer_id)
        or form.hidden.get("node_id") != str(request.node_id)
    ):
        return False

    expected: dict[str, str | bool] = {
        "fields[summary][ru]": request.title,
        "fields[summary][en]": request.title_en or request.title,
        "fields[desc][ru]": request.description,
        "fields[desc][en]": request.description_en or request.description,
        "fields[payment_msg][ru]": request.payment_msg or "",
        "fields[payment_msg][en]": request.payment_msg_en or "",
        # Uploaded photo IDs ("123,456"); no value means the saved form must
        # contain no images.
        "fields[images]": request.images or "",
        "price": format(request.price, "f"),
        "active": request.make_active,
        **request.extra_fields,
    }
    auto_delivery_enabled = request.auto_delivery_enabled or bool(request.auto_delivery_items)
    expected["auto_delivery"] = auto_delivery_enabled
    if auto_delivery_enabled:
        expected["secrets"] = "\n".join(request.auto_delivery_items)
    else:
        expected["amount"] = str(request.amount or 1)
    for name, wanted in expected.items():
        field = form.get(name)
        if field is None:
            if name == "auto_delivery" and wanted is False:
                # Some categories (e.g. game top-ups) have no auto-delivery
                # option at all; that matches a lot without auto-delivery.
                continue
            if name == "amount":
                # Services and fixed packages have no quantity field.
                continue
            return False
        if isinstance(wanted, bool):
            if field.kind != "checkbox" or field.checked is not wanted:
                return False
        elif field.kind == "checkbox":
            # A checkbox cannot reliably represent an expected text value.
            return False
        elif name == "price":
            try:
                if Decimal(field.value) != request.price:
                    return False
            except Exception:
                return False
        elif name == "amount":
            if _parse_offer_amount(field.value) != (request.amount or 1):
                return False
        elif name == "fields[images]":
            # The same photos, whatever the order or spacing FunPay stores.
            if _image_ids(field.value) != _image_ids(str(wanted)):
                return False
        elif name == "secrets":
            actual = field.value.replace("\r\n", "\n").strip()
            wanted_text = str(wanted).replace("\r\n", "\n").strip()
            if actual != wanted_text:
                return False
        elif "desc]" in name:
            actual = field.value.replace("\r\n", "\n").strip()
            wanted_text = str(wanted).replace("\r\n", "\n").strip()
            if actual != wanted_text:
                return False
        elif str(field.value).strip() != str(wanted).strip():
            return False
    return True


def _reconcile_offer(
    client: FunPayClient,
    offers: list[OwnOffer],
    request: PublishRequest,
) -> list[OwnOffer]:
    if request.known_existing_offer_ids is None:
        return []
    candidates = [
        offer for offer in offers
        if offer.offer_id not in request.known_existing_offer_ids
        and offer.offer_id not in request.linked_offer_ids
        and _offer_signature_matches(offer, request)
    ]
    verified = []
    for offer in candidates:
        try:
            if offer_form_matches_request(client, offer, request):
                verified.append(offer)
        except Exception as exc:
            # A newly published lot can be visible in the seller's list and
            # public page while FunPay's edit form is temporarily unavailable
            # or no longer parseable. Confirm its identity and ownership using
            # the public page before retaining the uncertain state.
            if _public_offer_matches_request(client, offer, request):
                verified.append(offer)
                continue
            raise UncertainPublishError(
                f"{UNCERTAIN_PUBLISH_MARKER} Не вдалося перевірити форму можливого лота #{offer.offer_id}. "
                "Автоматичне створення заблоковано; потрібна ручна звірка."
            ) from exc
    return verified


def _public_offer_matches_request(
    client: FunPayClient, offer: OwnOffer, request: PublishRequest
) -> bool:
    """Fallback verification when the edit form itself cannot be loaded.

    The candidate must be a new own offer with the requested identity, price,
    quantity and activity, and its public detail page must resolve to the same
    offer owned by the authenticated account.
    """
    if (
        not _summary_matches_strictly(offer.summary, request)
        or offer.price != request.price
        or _parse_offer_amount(offer.amount) != request.amount
        or offer.is_active != request.make_active
    ):
        return False
    try:
        status, body = client.probe_offer(offer.offer_id)
        if status != 200:
            return False
        detail = parse_offer_detail(body)
        if (
            detail.offer_id != offer.offer_id
            or not detail.seller_id
            or _normalize(detail.description) != _normalize(request.description)
            or len(detail.images) != len(_image_ids(request.images))
            or detail.auto_delivery
            != (request.auto_delivery_enabled or bool(request.auto_delivery_items))
        ):
            return False
        account = client.get_account_info()
        return detail.seller_id == str(account.user_id)
    except Exception:
        return False


def _state_warning(offer: OwnOffer, request: PublishRequest) -> str | None:
    if offer.is_active == request.make_active:
        return None
    expected = "активним" if request.make_active else "неактивним"
    actual = "активний" if offer.is_active else "неактивний"
    return f"Лот мав бути {expected}, але на FunPay він {actual}. Перевір його."


def build_offer_values(form: OfferForm, request: PublishRequest) -> dict[str, str | bool]:
    unknown = set(request.extra_fields) - {item.name for item in form.extra_fields}
    if unknown:
        raise PermanentPublishError(
            "У формі FunPay для цієї категорії немає полів: "
            + ", ".join(sorted(unknown))
            + ". Онови додаткові поля чернетки."
        )

    auto_delivery_enabled = (
        request.auto_delivery_enabled or bool(request.auto_delivery_items)
    )

    values: dict[str, str | bool] = {
        "fields[summary][ru]": request.title,
        "fields[summary][en]": request.title_en or request.title,
        "fields[desc][ru]": request.description,
        "fields[desc][en]": request.description_en or request.description,
        "fields[payment_msg][ru]": request.payment_msg or "",
        "fields[payment_msg][en]": request.payment_msg_en or "",
        "fields[images]": request.images or "",
        "price": format(request.price, "f"),
        "active": request.make_active,
        "auto_delivery": auto_delivery_enabled,
    }

    if auto_delivery_enabled:
        values["secrets"] = "\n".join(request.auto_delivery_items)
    elif form.get("amount") is None:
        # The category has no quantity (services, fixed packages).
        pass
    else:
        if request.source_offer_id is not None and (request.amount is None or request.amount <= 0):
            raise PermanentPublishError(
                "Для копіювання лота не визначено коректну кількість; публікацію зупинено."
            )
        values["amount"] = str(request.amount or 1)

    values.update(request.extra_fields)
    return values


def _describe_errors(form: OfferForm, errors: list[tuple[str, str]]) -> str:
    parts = []
    for name, message in errors:
        item = form.get(name)
        label = item.label if item is not None and item.label else name
        parts.append(f"{label}: {message}")
    return "; ".join(parts)


@contextmanager
def funpay_errors() -> Iterator[None]:
    """Keep the user message while attaching an English diagnostic for logs."""

    try:
        yield
    except FunPayTransientPageError as exc:
        log_detail = exc.log_detail or f"FunPay returned a transient page ({type(exc).__name__})."
        raise TransientPublishError(str(exc), log_detail=log_detail) from exc
    except FunPayPageError as exc:
        raise PermanentPublishError(
            str(exc),
            log_detail=f"FunPay error ({type(exc).__name__}).",
        ) from exc
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        message = f"FunPay відповів HTTP {status_code}."
        if status_code >= 500 or status_code == 429:
            raise TransientPublishError(
                message,
                log_detail=f"FunPay returned HTTP {status_code}.",
            ) from exc
        raise PermanentPublishError(
            message,
            log_detail=f"FunPay returned HTTP {status_code}.",
        ) from exc
    except httpx.TransportError as exc:
        raise TransientPublishError(
            f"Немає зв'язку з FunPay: {type(exc).__name__}.",
            log_detail=f"FunPay transport error ({type(exc).__name__}).",
        ) from exc


def describe_save_errors(form: OfferForm, result) -> str:
    details = _describe_errors(form, result.errors)
    message = result.error or "FunPay не зберіг лот."
    return f"{message} {details}".strip()


def publish_offer(
    client: FunPayClient,
    request: PublishRequest,
    before_save: BeforeSave | None = None,
) -> PublishResult:
    with funpay_errors():
        return _publish_offer(client, request, before_save)


def _publish_offer(
    client: FunPayClient,
    request: PublishRequest,
    before_save: BeforeSave | None = None,
) -> PublishResult:
    offers_before = client.get_own_offers(request.node_id)
    if not request.allow_create:
        exact = _reconcile_offer(client, offers_before, request)
        if len(exact) == 1:
            offer = exact[0]
            return PublishResult(
                offer_id=offer.offer_id,
                url=client.offer_edit_url(request.node_id, offer.offer_id),
                reused=True,
                warning=_state_warning(offer, request),
                is_active=offer.is_active,
            )
        reason = (
            "Знайдено кілька нових лотів, що збігаються з даними операції."
            if len(exact) > 1
            else "Не знайдено нового лота, який можна однозначно пов'язати з операцією."
        )
        raise UncertainPublishError(
            f"{UNCERTAIN_PUBLISH_MARKER} {reason} Автоматичне створення заблоковано; "
            "потрібна ручна звірка в списку власних лотів FunPay."
        )

    if request.source_offer_id is None:
        existing = _find_offers(offers_before, request)
        if existing:
            offer = max(existing, key=lambda item: item.offer_id)
            return PublishResult(
                offer_id=offer.offer_id,
                url=client.offer_edit_url(request.node_id, offer.offer_id),
                reused=True,
                warning=_state_warning(offer, request),
                is_active=offer.is_active,
            )
    else:
        title_matches = [
            offer for offer in offers_before
            if offer.offer_id not in request.linked_offer_ids
            # Loose on purpose: when unsure, refuse rather than risk a duplicate.
            and _summary_matches_loosely(offer.summary, request)
        ]
        if title_matches:
            raise PermanentPublishError(
                "Власний лот із назвою цього оголошення вже існує. Його неможливо "
                "достовірно пов'язати з новою операцією; перевір його вручну."
            )
        if before_save is None:
            raise PermanentPublishError(
                "Перед збереженням не вдалося зафіксувати список попередніх власних лотів. "
                "Публікацію зупинено для безпечного відновлення."
            )
    if before_save is not None:
        # Persist this exact pre-submit set before POST. A later reconciliation
        # may only consider offer IDs absent from the saved snapshot.
        before_save(offers_before)
        request = replace(
            request,
            known_existing_offer_ids=frozenset(offer.offer_id for offer in offers_before),
        )

    form = client.get_offer_form(request.node_id)
    publish_pacing.record_save()
    try:
        result = client.save_offer(
            form,
            build_offer_values(form, request),
            node_id=request.node_id,
        )
    except (httpx.HTTPError, FunPayPageError) as exc:
        raise UncertainPublishError(
            f"{UNCERTAIN_PUBLISH_MARKER} FunPay міг прийняти запит на збереження, але відповідь "
            "не підтверджена. Повторне створення заблоковано до звірки власних лотів."
        ) from exc

    if not result.done:
        message = describe_save_errors(form, result)
        raise PermanentPublishError(message, log_detail=message)

    try:
        offers_after = client.get_own_offers(request.node_id)
    except (httpx.HTTPError, FunPayPageError) as exc:
        raise UncertainPublishError(
            f"{UNCERTAIN_PUBLISH_MARKER} FunPay прийняв збереження, але перевірити власні лоти "
            "не вдалося. Повторне створення заблоковано до звірки."
        ) from exc
    def created_offers(offers):
        if request.known_existing_offer_ids is not None:
            found = _reconcile_offer(client, offers, request)
            if len(found) > 1:
                raise UncertainPublishError(
                    f"{UNCERTAIN_PUBLISH_MARKER} FunPay повернув кілька нових лотів із однаковими "
                    "даними. Перевір власні лоти вручну; створення заблоковано."
                )
            return found
        return _find_offers(offers, request)

    created = created_offers(offers_after)
    # FunPay lists a just-saved lot a few seconds late: look again a few times
    # before calling the result uncertain (which stops the category).
    for delay in RECONCILE_RETRY_DELAYS:
        if created:
            break
        time.sleep(delay)
        try:
            created = created_offers(client.get_own_offers(request.node_id))
        except (httpx.HTTPError, FunPayPageError):
            break
    if not created:
        # Retrying could create a duplicate, so a human has to check.
        raise UncertainPublishError(
            f"{UNCERTAIN_PUBLISH_MARKER} FunPay підтвердив збереження, але лот поки не знайдено "
            "серед твоїх лотів. Автоматичне повторне створення заблоковано; перевір FunPay вручну."
        )

    offer = max(created, key=lambda item: item.offer_id)
    return PublishResult(
        offer_id=offer.offer_id,
        url=client.offer_edit_url(request.node_id, offer.offer_id),
        warning=_state_warning(offer, request),
        is_active=offer.is_active,
    )


def make_funpay_publisher(golden_key: str) -> Publisher:
    def publish_with_snapshot(request: PublishRequest, before_save=None) -> PublishResult:
        with FunPayClient(golden_key) as client:
            return publish_offer(client, request, before_save=before_save)

    publish_with_snapshot.supports_before_save = True
    return publish_with_snapshot
