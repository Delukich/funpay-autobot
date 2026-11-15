"""Managing offers that are already on FunPay.

Verified against FunPay (2026-11-03): an existing offer is edited with the
same `/lots/offerEdit?node=N&offer=ID` form as a new one, and deleted by
submitting that form with `deleted=1` (FunPay's own lots.min.js does the
same). Every change is checked by reading the seller's offers afterwards.
"""

import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import ListingDraft, Publication
from app.db.models.publication import (
    OFFER_STATE_ACTIVE,
    OFFER_STATE_DELETED,
    OFFER_STATE_INACTIVE,
    OFFER_STATE_MISSING,
)
from app.integrations.funpay.client import FunPayClient
from app.integrations.funpay.offers import OfferForm, OwnOffer
from app.services.funpay_publisher import (
    PermanentPublishError,
    describe_save_errors,
    funpay_errors,
)


@dataclass(frozen=True)
class OfferChanges:
    price: Decimal | None = None
    amount: int | None = None
    active: bool | None = None

    @property
    def empty(self) -> bool:
        return self.price is None and self.amount is None and self.active is None


@dataclass(frozen=True)
class OfferSyncResult:
    checked: int
    active: int
    inactive: int
    missing: int


def offer_state(offer: OwnOffer | None) -> str:
    if offer is None:
        return OFFER_STATE_MISSING
    return OFFER_STATE_ACTIVE if offer.is_active else OFFER_STATE_INACTIVE


def apply_offer_snapshot(publication: Publication, offer: OwnOffer | None) -> None:
    publication.offer_state = offer_state(offer)
    publication.offer_checked_at = datetime.now(timezone.utc)
    if offer is not None:
        publication.offer_price = offer.price
        publication.offer_amount = offer.amount


def _find(client: FunPayClient, node_id: int, offer_id: int) -> OwnOffer | None:
    return next(
        (offer for offer in client.get_own_offers(node_id) if offer.offer_id == offer_id),
        None,
    )


def _load_form(client: FunPayClient, node_id: int, offer_id: int) -> OfferForm:
    form = client.get_offer_form(node_id, offer_id)
    if form.hidden.get("offer_id") != str(offer_id):
        raise PermanentPublishError(
            f"FunPay не відкрив форму лота #{offer_id}. Можливо, його вже видалено."
        )
    return form


def update_offer(
    client: FunPayClient,
    node_id: int,
    offer_id: int,
    changes: OfferChanges,
) -> OwnOffer:
    """Change price, amount or activity of an own offer and verify it."""

    with funpay_errors():
        form = _load_form(client, node_id, offer_id)

        values: dict[str, str | bool] = {}
        if changes.price is not None:
            values["price"] = format(changes.price, "f")
        if changes.amount is not None:
            if form.get("amount") is None:
                raise PermanentPublishError(
                    "У цій категорії FunPay немає кількості (послуги, фіксовані пакети)."
                )
            if form.get("auto_delivery") and form.get("auto_delivery").checked:
                raise PermanentPublishError(
                    "У лота ввімкнена автовидача: FunPay рахує наявність сам."
                )
            values["amount"] = str(changes.amount)
        if changes.active is not None:
            values["active"] = changes.active

        result = client.save_offer(form, values, node_id=node_id)
        if not result.done:
            raise PermanentPublishError(describe_save_errors(form, result))

        offer = _find(client, node_id, offer_id)

    if offer is None:
        raise PermanentPublishError(
            "FunPay підтвердив зміни, але лот не знайдено серед твоїх лотів."
        )

    mismatches = []
    if changes.price is not None and offer.price != changes.price:
        mismatches.append(f"ціна {offer.price} замість {changes.price}")
    if changes.amount is not None and offer.amount != str(changes.amount):
        mismatches.append(f"наявність {offer.amount} замість {changes.amount}")
    if changes.active is not None and offer.is_active != changes.active:
        mismatches.append("інша активність")
    if mismatches:
        raise PermanentPublishError(
            "FunPay зберіг лот, але показує інші значення: " + ", ".join(mismatches) + "."
        )

    return offer


def delete_offer(client: FunPayClient, node_id: int, offer_id: int) -> None:
    """Delete an own offer and verify it disappeared."""

    with funpay_errors():
        # Make replacement retries idempotent: a crash or lost response after
        # deletion must not turn an already deleted old offer into a hard error.
        existing = _find(client, node_id, offer_id)
        if existing is None:
            status, body = client.probe_offer(offer_id)
            if status == 404 and any(
                marker in body[:3000].casefold()
                for marker in ("пропозицію не знайдено", "предложение не найдено", "offer not found")
            ):
                return
            raise PermanentPublishError(
                f"Не вдалося підтвердити, що старий лот #{offer_id} видалений; "
                "заміна залишена незавершеною."
            )
        form = _load_form(client, node_id, offer_id)
        result = client.save_offer(form, {"deleted": "1"}, node_id=node_id)
        if not result.done:
            raise PermanentPublishError(describe_save_errors(form, result))

        still_there = _find(client, node_id, offer_id)

    if still_there is not None:
        raise PermanentPublishError("FunPay підтвердив видалення, але лот досі є серед твоїх лотів.")


def tracked_publications(db: Session) -> list[Publication]:
    """Published tasks whose offer is expected to exist on FunPay."""

    return list(
        db.scalars(
            select(Publication).where(
                Publication.status == "published",
                Publication.funpay_offer_id.is_not(None),
                Publication.funpay_node_id.is_not(None),
                or_(
                    Publication.offer_state.is_(None),
                    Publication.offer_state != OFFER_STATE_DELETED,
                ),
            )
        )
    )


def sync_offer_states(
    db: Session,
    client: FunPayClient,
    pause_seconds: float = 0.0,
    sleep=time.sleep,
) -> OfferSyncResult:
    """Read own offers per subcategory and store each offer's current state.

    `pause_seconds` spaces the page loads out (background monitor), so many
    categories do not hit FunPay's rate limit at once.
    """

    by_node: dict[int, list[Publication]] = defaultdict(list)
    for publication in tracked_publications(db):
        by_node[publication.funpay_node_id].append(publication)

    offers_by_node = {}
    with funpay_errors():
        for index, node_id in enumerate(by_node):
            if index and pause_seconds:
                sleep(pause_seconds)
            offers_by_node[node_id] = client.get_own_offers(node_id)

    counts = defaultdict(int)
    for node_id, publications in by_node.items():
        offers = {offer.offer_id: offer for offer in offers_by_node[node_id]}
        for publication in publications:
            apply_offer_snapshot(publication, offers.get(publication.funpay_offer_id))
            counts[publication.offer_state] += 1

    db.commit()

    return OfferSyncResult(
        checked=sum(counts.values()),
        active=counts[OFFER_STATE_ACTIVE],
        inactive=counts[OFFER_STATE_INACTIVE],
        missing=counts[OFFER_STATE_MISSING],
    )


def record_offer_update(
    db: Session,
    publication: Publication,
    offer: OwnOffer,
    changes: OfferChanges,
) -> None:
    apply_offer_snapshot(publication, offer)
    if changes.active is not None:
        publication.make_active = changes.active

    # Keep the local draft in line with what is on FunPay.
    draft = db.get(ListingDraft, publication.draft_id)
    if draft is not None:
        if changes.price is not None:
            draft.price = changes.price
        if changes.amount is not None:
            draft.amount = changes.amount

    db.commit()


def record_offer_deleted(db: Session, publication: Publication) -> None:
    publication.offer_state = OFFER_STATE_DELETED
    publication.offer_checked_at = datetime.now(timezone.utc)

    # The draft can be edited and published again.
    draft = db.get(ListingDraft, publication.draft_id)
    if draft is not None and draft.status == "published":
        draft.status = "ready"

    db.commit()
