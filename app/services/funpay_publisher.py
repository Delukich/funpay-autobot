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
from dataclasses import dataclass, field
from decimal import Decimal

import httpx

from app.core.errors import ServiceError
from app.integrations.funpay.client import FunPayClient
from app.integrations.funpay.offers import FunPayPageError, OfferForm, OwnOffer


class PublishError(ServiceError):
    """FunPay refused or failed an operation; the API answers 502."""

    status_code = 502
    retryable = False


class PermanentPublishError(PublishError):
    """Retrying will not help: invalid data, access denied, unknown state."""


class TransientPublishError(PublishError):
    """Network or server problem; the task may be retried."""

    retryable = True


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


@dataclass(frozen=True)
class PublishResult:
    offer_id: int
    url: str
    reused: bool = False
    warning: str | None = None
    is_active: bool | None = None


Publisher = Callable[[PublishRequest], PublishResult]


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def _find_offers(offers: list[OwnOffer], request: PublishRequest) -> list[OwnOffer]:
    titles = {_normalize(request.title)}
    if request.title_en:
        titles.add(_normalize(request.title_en))
    return [
        offer
        for offer in offers
        if _normalize(offer.summary) in titles
        and offer.offer_id not in request.linked_offer_ids
    ]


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
    else:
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
    """Turn FunPay/HTTP failures into PublishError with a readable message."""

    try:
        yield
    except FunPayPageError as exc:
        raise PermanentPublishError(str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        message = f"FunPay відповів HTTP {status_code}."
        if status_code >= 500 or status_code == 429:
            raise TransientPublishError(message) from exc
        raise PermanentPublishError(message) from exc
    except httpx.TransportError as exc:
        raise TransientPublishError(
            f"Немає зв'язку з FunPay: {type(exc).__name__}."
        ) from exc


def describe_save_errors(form: OfferForm, result) -> str:
    details = _describe_errors(form, result.errors)
    message = result.error or "FunPay не зберіг лот."
    return f"{message} {details}".strip()


def publish_offer(client: FunPayClient, request: PublishRequest) -> PublishResult:
    with funpay_errors():
        return _publish_offer(client, request)


def _publish_offer(client: FunPayClient, request: PublishRequest) -> PublishResult:
    existing = _find_offers(client.get_own_offers(request.node_id), request)
    if existing:
        offer = max(existing, key=lambda item: item.offer_id)
        return PublishResult(
            offer_id=offer.offer_id,
            url=client.offer_edit_url(request.node_id, offer.offer_id),
            reused=True,
            warning=_state_warning(offer, request),
            is_active=offer.is_active,
        )

    form = client.get_offer_form(request.node_id)
    result = client.save_offer(
        form,
        build_offer_values(form, request),
        node_id=request.node_id,
    )

    if not result.done:
        raise PermanentPublishError(describe_save_errors(form, result))

    created = _find_offers(client.get_own_offers(request.node_id), request)
    if not created:
        # Retrying could create a duplicate, so a human has to check.
        raise PermanentPublishError(
            "FunPay підтвердив збереження, але лот не знайдено серед твоїх лотів. "
            "Перевір категорію на FunPay вручну."
        )

    offer = max(created, key=lambda item: item.offer_id)
    return PublishResult(
        offer_id=offer.offer_id,
        url=client.offer_edit_url(request.node_id, offer.offer_id),
        warning=_state_warning(offer, request),
        is_active=offer.is_active,
    )


def make_funpay_publisher(golden_key: str) -> Publisher:
    def publish(request: PublishRequest) -> PublishResult:
        with FunPayClient(golden_key) as client:
            return publish_offer(client, request)

    return publish
