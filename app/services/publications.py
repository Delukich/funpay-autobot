from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import ListingDraft, Publication
from app.db.models.publication import (
    OFFER_STATE_DELETED,
    PUBLICATION_ACTIVE_STATUSES,
)
from app.services.drafts import get_readiness_errors


class PublicationServiceError(Exception):
    def __init__(self, message: str, status_code: int):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def create_publication(
    db: Session,
    draft_id: int,
    scheduled_at=None,
    make_active: bool = True,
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

    publication = Publication(
        draft_id=draft.id,
        status="pending",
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

    if publication.status != "pending":
        raise PublicationServiceError(
            "Скасувати можна лише завдання зі статусом pending.",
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
