from collections.abc import Generator
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.services.publications import (
    PublicationServiceError,
    cancel_publication,
    create_publication,
    get_publication,
    list_publications,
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
]


class PublicationCreate(BaseModel):
    draft_id: int = Field(gt=0)
    scheduled_at: datetime | None = None
    make_active: bool = True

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
    make_active: bool
    scheduled_at: datetime | None
    published_at: datetime | None
    attempts: int
    next_attempt_at: datetime | None
    funpay_offer_id: int | None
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
