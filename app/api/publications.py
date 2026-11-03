from collections.abc import Generator
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.publication import OFFER_STATE_DELETED
from app.db.session import SessionLocal
from app.integrations.funpay.client import FunPayClient
from app.services.funpay_offers import (
    OfferChanges,
    delete_offer,
    record_offer_deleted,
    record_offer_update,
    sync_offer_states,
    update_offer,
)
from app.services.funpay_publisher import PublishError, funpay_errors
from app.services.publications import (
    PublicationServiceError,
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


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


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
    external_url: str | None
    error_message: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


def handle_service_error(error: PublicationServiceError) -> None:
    raise HTTPException(
        status_code=error.status_code,
        detail=error.message,
    ) from None


def handle_database_error() -> None:
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Не вдалося виконати операцію з публікацією.",
    ) from None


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
    try:
        return create_publication(
            db,
            draft_id=data.draft_id,
            scheduled_at=data.scheduled_at,
            make_active=data.make_active,
            mode=data.mode,
        )
    except PublicationServiceError as error:
        handle_service_error(error)
    except SQLAlchemyError:
        db.rollback()
        handle_database_error()


@router.get("/{publication_id}", response_model=PublicationRead)
def get_publication_by_id(
    publication_id: int,
    db: Session = Depends(get_db),
):
    try:
        return get_publication(db, publication_id)
    except PublicationServiceError as error:
        handle_service_error(error)


@router.patch(
    "/{publication_id}/cancel",
    response_model=PublicationRead,
)
def cancel_publication_by_id(
    publication_id: int,
    db: Session = Depends(get_db),
):
    try:
        return cancel_publication(db, publication_id)
    except PublicationServiceError as error:
        handle_service_error(error)
    except SQLAlchemyError:
        db.rollback()
        handle_database_error()


@router.post(
    "/{publication_id}/retry",
    response_model=PublicationRead,
)
def retry_publication_by_id(
    publication_id: int,
    db: Session = Depends(get_db),
):
    try:
        return retry_publication(db, publication_id)
    except PublicationServiceError as error:
        handle_service_error(error)
    except SQLAlchemyError:
        db.rollback()
        handle_database_error()


class OfferUpdate(BaseModel):
    price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    amount: int | None = Field(default=None, ge=0, le=1_000_000)
    active: bool | None = None


class OfferSyncRead(BaseModel):
    checked: int
    active: int
    inactive: int
    missing: int


def funpay_client() -> FunPayClient:
    if not settings.FUNPAY_GOLDEN_KEY:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ключ FunPay не налаштовано в .env.",
        )
    return FunPayClient(settings.FUNPAY_GOLDEN_KEY)


def get_published_offer(db: Session, publication_id: int):
    try:
        publication = get_publication(db, publication_id)
    except PublicationServiceError as error:
        handle_service_error(error)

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


def handle_publish_error(error: PublishError) -> None:
    raise HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail=error.message,
    ) from None


@router.post("/sync-offers", response_model=OfferSyncRead)
def sync_offers(db: Session = Depends(get_db)):
    """Check on FunPay which published offers are active, inactive or gone."""

    try:
        with funpay_client() as client:
            return sync_offer_states(db, client)
    except PublishError as error:
        db.rollback()
        handle_publish_error(error)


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

    try:
        with funpay_client() as client:
            offer = update_offer(
                client,
                publication.funpay_node_id,
                publication.funpay_offer_id,
                changes,
            )
    except PublishError as error:
        handle_publish_error(error)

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

    try:
        with funpay_client() as client:
            delete_offer(client, publication.funpay_node_id, publication.funpay_offer_id)
    except PublishError as error:
        handle_publish_error(error)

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
    try:
        return manual_publication_data(db, get_publication(db, publication_id))
    except PublicationServiceError as error:
        handle_service_error(error)


@router.post("/{publication_id}/confirm", response_model=PublicationRead)
def confirm_manual(
    publication_id: int,
    data: ManualConfirm,
    db: Session = Depends(get_db),
):
    """Link an offer the user placed on FunPay by hand (checked on FunPay)."""

    client = FunPayClient(settings.FUNPAY_GOLDEN_KEY) if settings.FUNPAY_GOLDEN_KEY else None

    def find_offer(node_id, offer_id):
        offers = client.get_own_offers(node_id)
        return next((offer for offer in offers if offer.offer_id == offer_id), None)

    try:
        with funpay_errors():
            return confirm_manual_publication(
                db,
                publication_id,
                data.offer,
                find_offer=find_offer if client else None,
            )
    except PublicationServiceError as error:
        handle_service_error(error)
    except PublishError as error:
        db.rollback()
        handle_publish_error(error)
    finally:
        if client is not None:
            client.close()
