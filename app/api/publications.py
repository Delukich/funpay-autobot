from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.api.deps import funpay_client, funpay_configured
from app.db.models.publication import OFFER_STATE_DELETED
from app.db.session import get_db
from app.db.models import ListingDraft
from app.core.errors import ServiceError
from app.jobs.publication_worker import build_publish_request
from app.services.funpay_publisher import UNCERTAIN_PUBLISH_MARKER, offer_form_matches_request
from app.services.funpay_offers import (
    OfferChanges,
    delete_offer,
    record_offer_deleted,
    record_offer_update,
    sync_offer_states,
    update_offer,
)
from app.services.funpay_publisher import funpay_errors
from app.services.publications import (
    cancel_publication,
    create_publication,
    confirm_manual_publication,
    get_publication,
    list_publications,
    manual_publication_data,
    retry_publication,
)

router = APIRouter(
    prefix="/api/publications",
    tags=["Publications"],
)



PublicationStatus = Literal[
    "pending",
    "processing",
    "published",
    "failed",
    "cancelled",
    "manual",
]


class PublicationCreate(BaseModel):
    draft_id: int = Field(gt=0)
    scheduled_at: datetime | None = None
    make_active: bool = True
    mode: Literal["auto", "manual"] = "auto"

    @field_validator("scheduled_at")
    @classmethod
    def validate_scheduled_at(
        cls,
        value: datetime | None,
    ) -> datetime | None:
        if value is None:
            return None

        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(
                "scheduled_at повинен містити часовий пояс."
            )

        if value <= datetime.now(timezone.utc):
            raise ValueError(
                "Час запланованої публікації повинен бути в майбутньому."
            )

        return value


class PublicationRead(BaseModel):
    id: int
    draft_id: int
    status: PublicationStatus
    mode: str
    make_active: bool
    scheduled_at: datetime | None
    published_at: datetime | None
    attempts: int
    next_attempt_at: datetime | None
    funpay_offer_id: int | None
    funpay_node_id: int | None
    offer_state: str | None
    offer_price: Decimal | None
    offer_amount: str | None
    offer_checked_at: datetime | None
    # Watch over the competitor offer this copy was made from.
    original_state: str | None = None
    original_checked_at: datetime | None = None
    replaced_at: datetime | None = None
    replaced_by_offer_id: int | None = None
    external_url: str | None
    error_message: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


@router.get("", response_model=list[PublicationRead])
def get_publications(
    publication_status: PublicationStatus | None = Query(
        default=None,
        alias="status",
    ),
    db: Session = Depends(get_db),
):
    return list_publications(db, publication_status)


@router.post(
    "",
    response_model=PublicationRead,
    status_code=status.HTTP_201_CREATED,
)
def post_publication(
    data: PublicationCreate,
    db: Session = Depends(get_db),
):
    return create_publication(
        db,
        draft_id=data.draft_id,
        scheduled_at=data.scheduled_at,
        make_active=data.make_active,
        mode=data.mode,
    )


@router.get("/{publication_id}", response_model=PublicationRead)
def get_publication_by_id(
    publication_id: int,
    db: Session = Depends(get_db),
):
    return get_publication(db, publication_id)


@router.patch(
    "/{publication_id}/cancel",
    response_model=PublicationRead,
)
def cancel_publication_by_id(
    publication_id: int,
    db: Session = Depends(get_db),
):
    return cancel_publication(db, publication_id)


@router.post(
    "/{publication_id}/retry",
    response_model=PublicationRead,
)
def retry_publication_by_id(
    publication_id: int,
    db: Session = Depends(get_db),
):
    return retry_publication(db, publication_id)


class OfferUpdate(BaseModel):
    price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    amount: int | None = Field(default=None, ge=0, le=1_000_000)
    active: bool | None = None


class OfferSyncRead(BaseModel):
    checked: int
    active: int
    inactive: int
    missing: int


def get_published_offer(db: Session, publication_id: int):
    publication = get_publication(db, publication_id)

    if (
        publication.status != "published"
        or publication.funpay_offer_id is None
        or publication.funpay_node_id is None
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Для цього завдання немає лота на FunPay.",
        )

    if publication.offer_state == OFFER_STATE_DELETED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Лот уже видалено.",
        )

    return publication


@router.post("/sync-offers", response_model=OfferSyncRead)
def sync_offers(db: Session = Depends(get_db)):
    """Check on FunPay which published offers are active, inactive or gone."""

    with funpay_client() as client:
        return sync_offer_states(db, client)


@router.patch("/{publication_id}/offer", response_model=PublicationRead)
def update_publication_offer(
    publication_id: int,
    data: OfferUpdate,
    db: Session = Depends(get_db),
):
    """Change price, amount or activity of the published offer on FunPay."""

    changes = OfferChanges(price=data.price, amount=data.amount, active=data.active)
    if changes.empty:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Вкажи, що змінити: ціну, наявність або активність.",
        )

    publication = get_published_offer(db, publication_id)

    with funpay_client() as client:
        offer = update_offer(
            client,
            publication.funpay_node_id,
            publication.funpay_offer_id,
            changes,
        )

    record_offer_update(db, publication, offer, changes)
    db.refresh(publication)
    return publication


@router.delete("/{publication_id}/offer", response_model=PublicationRead)
def delete_publication_offer(
    publication_id: int,
    db: Session = Depends(get_db),
):
    """Delete the published offer from FunPay; the draft becomes ready again."""

    publication = get_published_offer(db, publication_id)

    with funpay_client() as client:
        delete_offer(client, publication.funpay_node_id, publication.funpay_offer_id)

    record_offer_deleted(db, publication)
    db.refresh(publication)
    return publication


class ManualPublicationData(BaseModel):
    node_id: int
    offer_form_url: str
    title: str
    title_en: str
    description: str
    description_en: str
    price: Decimal | None
    amount: int
    make_active: bool
    extra_fields: dict[str, str]
    auto_delivery_items: str | None


class ManualConfirm(BaseModel):
    offer: str = Field(min_length=1, max_length=500)


@router.get("/{publication_id}/manual-data", response_model=ManualPublicationData)
def get_manual_data(publication_id: int, db: Session = Depends(get_db)):
    return manual_publication_data(db, get_publication(db, publication_id))


@router.post("/{publication_id}/confirm", response_model=PublicationRead)
def confirm_manual(
    publication_id: int,
    data: ManualConfirm,
    db: Session = Depends(get_db),
):
    """Link an offer the user placed on FunPay by hand (checked on FunPay)."""

    publication = get_publication(db, publication_id)
    uncertain_copy = (
        publication.status == "failed"
        and (publication.error_message or "").startswith(UNCERTAIN_PUBLISH_MARKER)
    )
    if not funpay_configured():
        if uncertain_copy:
            raise ServiceError("Для звірки невизначеної публікації потрібен налаштований ключ FunPay.", 503)
        return confirm_manual_publication(db, publication_id, data.offer)

    with funpay_client() as client, funpay_errors():

        def find_offer(node_id, offer_id):
            offers = client.get_own_offers(node_id)
            return next((offer for offer in offers if offer.offer_id == offer_id), None)

        def verify_offer(node_id, offer):
            draft = db.get(ListingDraft, publication.draft_id)
            if draft is None:
                return False
            request = build_publish_request(db, draft, publication)
            return request.node_id == node_id and offer_form_matches_request(client, offer, request)

        return confirm_manual_publication(
            db,
            publication_id,
            data.offer,
            find_offer=find_offer,
            verify_offer=verify_offer if uncertain_copy else None,
        )
