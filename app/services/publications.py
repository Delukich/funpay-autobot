import re
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.errors import ServiceError
from app.db.models import FunPayCategory, ListingDraft, Publication
from app.db.models.publication import (
    OFFER_STATE_DELETED,
    PUBLICATION_ACTIVE_STATUSES,
    PUBLICATION_MODE_AUTO,
    PUBLICATION_MODE_MANUAL,
)
from app.services.funpay_publisher import UNCERTAIN_PUBLISH_MARKER
from app.services.drafts import get_readiness_errors


class PublicationServiceError(ServiceError):
    pass


def create_publication(
    db: Session,
    draft_id: int,
    scheduled_at=None,
    make_active: bool = True,
    mode: str = PUBLICATION_MODE_AUTO,
) -> Publication:
    draft = db.get(ListingDraft, draft_id)

    if draft is None:
        raise PublicationServiceError("Чернетку не знайдено.", 404)

    if draft.status != "ready":
        raise PublicationServiceError(
            "Для публікації чернетка повинна мати статус ready.",
            409,
        )

    # The category may have been removed on FunPay since the draft was ready.
    readiness_errors = get_readiness_errors(db, draft)
    if readiness_errors:
        raise PublicationServiceError(" ".join(readiness_errors), 422)

    ensure_no_open_publication(db, draft.id)

    manual = mode == PUBLICATION_MODE_MANUAL
    if manual and scheduled_at is not None:
        raise PublicationServiceError(
            "Ручну публікацію не можна запланувати: ти розміщуєш лот сам.",
            422,
        )

    publication = Publication(
        draft_id=draft.id,
        status="manual" if manual else "pending",
        mode=mode,
        scheduled_at=scheduled_at,
        make_active=make_active,
    )

    try:
        db.add(publication)
        db.commit()
        db.refresh(publication)
        return publication
    except Exception:
        db.rollback()
        raise


def ensure_no_open_publication(
    db: Session,
    draft_id: int,
    exclude_id: int | None = None,
) -> None:
    """One queued/running task per draft; a published draft is not re-queued."""

    statement = select(Publication).where(
        Publication.draft_id == draft_id,
        or_(
            Publication.status.in_(PUBLICATION_ACTIVE_STATUSES),
            # A published offer that was deleted no longer blocks the draft.
            (Publication.status == "published")
            & or_(
                Publication.offer_state.is_(None),
                Publication.offer_state != OFFER_STATE_DELETED,
            ),
        ),
    )
    if exclude_id is not None:
        statement = statement.where(Publication.id != exclude_id)

    existing = db.scalars(statement.limit(1)).first()
    if existing is None:
        return

    if existing.status == "published":
        raise PublicationServiceError(
            f"Чернетку вже опубліковано (завдання #{existing.id}).",
            409,
        )
    raise PublicationServiceError(
        f"Для чернетки вже є завдання #{existing.id} у черзі.",
        409,
    )


def retry_publication(
    db: Session,
    publication_id: int,
) -> Publication:
    """Queue a failed task again. Safe: the publisher links an existing offer."""

    publication = get_publication(db, publication_id)

    if publication.status != "failed":
        raise PublicationServiceError(
            "Повторити можна лише завдання зі статусом failed.",
            409,
        )

    ensure_no_open_publication(db, publication.draft_id, exclude_id=publication.id)

    draft = db.get(ListingDraft, publication.draft_id)
    if draft is None or draft.status != "ready":
        raise PublicationServiceError(
            "Для повтору чернетка повинна мати статус ready.",
            409,
        )

    readiness_errors = get_readiness_errors(db, draft)
    if readiness_errors:
        raise PublicationServiceError(" ".join(readiness_errors), 422)

    publication.status = "pending"
    publication.attempts = 0
    publication.next_attempt_at = None
    if not (publication.error_message or "").startswith(UNCERTAIN_PUBLISH_MARKER):
        publication.error_message = None

    try:
        db.commit()
        db.refresh(publication)
        return publication
    except Exception:
        db.rollback()
        raise


def list_publications(
    db: Session,
    publication_status: str | None = None,
) -> list[Publication]:
    statement = select(Publication).order_by(
        Publication.id.desc()
    )

    if publication_status is not None:
        statement = statement.where(
            Publication.status == publication_status
        )

    return list(db.scalars(statement).all())


def get_publication(
    db: Session,
    publication_id: int,
) -> Publication:
    publication = db.get(Publication, publication_id)

    if publication is None:
        raise PublicationServiceError(
            "Завдання публікації не знайдено.",
            404,
        )

    return publication


def cancel_publication(
    db: Session,
    publication_id: int,
) -> Publication:
    publication = get_publication(db, publication_id)

    if publication.status not in ("pending", "manual"):
        raise PublicationServiceError(
            "Скасувати можна лише завдання, що очікує виконання.",
            409,
        )

    publication.status = "cancelled"

    try:
        db.commit()
        db.refresh(publication)
        return publication
    except Exception:
        db.rollback()
        raise


def parse_offer_reference(value: str) -> int:
    """Offer ID from "80951666" or a FunPay link with offer=/id=."""

    value = value.strip()
    if value.isdigit():
        return int(value)

    match = re.search(r"[?&](?:offer|id)=(\d+)", value)
    if match:
        return int(match.group(1))

    raise PublicationServiceError(
        "Вкажи ID лота або посилання на нього з FunPay.",
        422,
    )


def manual_publication_data(db: Session, publication: Publication) -> dict:
    """Everything the user needs to place the offer on FunPay by hand."""

    draft = db.get(ListingDraft, publication.draft_id)
    category = (
        db.get(FunPayCategory, draft.funpay_subcategory_id)
        if draft is not None and draft.funpay_subcategory_id
        else None
    )
    if draft is None or category is None:
        raise PublicationServiceError("Чернетку або її категорію не знайдено.", 404)

    return {
        "node_id": category.funpay_id,
        "offer_form_url": f"https://funpay.com/lots/offerEdit?node={category.funpay_id}",
        "title": draft.title,
        "title_en": draft.title_en or draft.title,
        "description": draft.description,
        "description_en": draft.description_en or draft.description,
        "price": draft.price,
        "amount": draft.amount or 1,
        "make_active": publication.make_active,
        "extra_fields": draft.extra_fields or {},
        "auto_delivery_items": draft.auto_delivery_items,
    }


def confirm_manual_publication(
    db: Session,
    publication_id: int,
    offer_reference: str,
    find_offer=None,
    verify_offer=None,
) -> Publication:
    """Link a manually placed offer.

    find_offer(node_id, offer_id) returns the own offer or None; when it is
    given (FunPay key configured) the offer must exist on FunPay.
    """

    publication = get_publication(db, publication_id)

    uncertain_copy = (
        publication.status == "failed"
        and (publication.error_message or "").startswith(UNCERTAIN_PUBLISH_MARKER)
    )
    if publication.status != "manual" and not uncertain_copy:
        raise PublicationServiceError(
            "Підтвердити можна лише ручне завдання або невизначений результат копіювання.",
            409,
        )

    offer_id = parse_offer_reference(offer_reference)
    data = manual_publication_data(db, publication)
    node_id = data["node_id"]

    linked = db.scalar(
        select(Publication.id).where(
            Publication.funpay_offer_id == offer_id,
            Publication.id != publication.id,
        )
    )
    if linked is not None:
        raise PublicationServiceError(
            f"Лот #{offer_id} уже прив'язано до завдання #{linked}.",
            409,
        )

    now = datetime.now(timezone.utc)
    note = None

    if uncertain_copy and (find_offer is None or verify_offer is None):
        raise PublicationServiceError(
            "Для безпечної звірки потрібне підключення до FunPay.", 503
        )
    if find_offer is None:
        note = "Ключ FunPay не налаштовано: наявність лота не перевірено."
    else:
        offer = find_offer(node_id, offer_id)
        if offer is None:
            raise PublicationServiceError(
                f"Лота #{offer_id} немає серед твоїх лотів у цій категорії FunPay.",
                422,
            )
        if uncertain_copy and not verify_offer(node_id, offer):
            raise PublicationServiceError(
                f"Лот #{offer_id} належить акаунту й категорії, але його поля не збігаються "
                "з даними невизначеної публікації.",
                422,
            )
        if uncertain_copy:
            note = "Невизначений результат вручну звірено: власний лот та його поля підтверджено."
        publication.offer_state = "active" if offer.is_active else "inactive"
        publication.offer_price = offer.price
        publication.offer_amount = offer.amount
        publication.offer_checked_at = now

    publication.status = "published"
    publication.published_at = now
    publication.funpay_offer_id = offer_id
    publication.funpay_node_id = node_id
    publication.external_url = f"https://funpay.com/lots/offerEdit?node={node_id}&offer={offer_id}"
    publication.error_message = note

    draft = db.get(ListingDraft, publication.draft_id)
    draft.status = "published"

    try:
        db.commit()
        db.refresh(publication)
        return publication
    except Exception:
        db.rollback()
        raise
