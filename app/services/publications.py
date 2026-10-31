from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ListingDraft, Publication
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

    publication = Publication(
        draft_id=draft.id,
        status="pending",
        scheduled_at=scheduled_at,
    )

    try:
        db.add(publication)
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
