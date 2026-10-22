
from collections.abc import Generator
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import ListingDraft, Product
from app.db.session import SessionLocal

router = APIRouter(prefix="/api/drafts", tags=["Drafts"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class DraftCreate(BaseModel):
    product_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1)
    funpay_subcategory_id: int | None = Field(default=None, gt=0)

    @field_validator("title", "description", mode="before")
    @classmethod
    def strip_text(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Поле повинно містити текст.")

        value = value.strip()

        if not value:
            raise ValueError("Поле не може бути порожнім.")

        return value


class DraftUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1)
    funpay_subcategory_id: int | None = Field(default=None, gt=0)

    @field_validator("title", "description", mode="before")
    @classmethod
    def strip_text(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Поле повинно містити текст.")

        value = value.strip()

        if not value:
            raise ValueError("Поле не може бути порожнім.")

        return value


class DraftStatusUpdate(BaseModel):
    status: Literal["draft", "ready"]


class DraftRead(BaseModel):
    id: int
    product_id: int
    title: str
    description: str
    funpay_subcategory_id: int | None
    status: str

    model_config = ConfigDict(from_attributes=True)


@router.get("", response_model=list[DraftRead])
def list_drafts(db: Session = Depends(get_db)):
    statement = select(ListingDraft).order_by(ListingDraft.id.desc())
    return db.scalars(statement).all()


@router.post(
    "",
    response_model=DraftRead,
    status_code=status.HTTP_201_CREATED,
)
def create_draft(
    data: DraftCreate,
    db: Session = Depends(get_db),
):
    product = db.get(Product, data.product_id)

    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Товар не знайдено.",
        )

    draft = ListingDraft(
        product_id=data.product_id,
        title=data.title,
        description=data.description,
        funpay_subcategory_id=data.funpay_subcategory_id,
        status="draft",
    )
    db.add(draft)

    try:
        db.commit()
        db.refresh(draft)
        return draft
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося зберегти чернетку.",
        ) from None


@router.put("/{draft_id}", response_model=DraftRead)
def update_draft(
    draft_id: int,
    data: DraftUpdate,
    db: Session = Depends(get_db),
):
    draft = db.get(ListingDraft, draft_id)

    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Чернетку не знайдено.",
        )

    draft.title = data.title
    draft.description = data.description
    draft.funpay_subcategory_id = data.funpay_subcategory_id

    try:
        db.commit()
        db.refresh(draft)
        return draft
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося оновити чернетку.",
        ) from None


@router.patch("/{draft_id}/status", response_model=DraftRead)
def update_draft_status(
    draft_id: int,
    data: DraftStatusUpdate,
    db: Session = Depends(get_db),
):
    draft = db.get(ListingDraft, draft_id)

    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Чернетку не знайдено.",
        )

    draft.status = data.status

    try:
        db.commit()
        db.refresh(draft)
        return draft
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося змінити статус чернетки.",
        ) from None


@router.delete(
    "/{draft_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_draft(
    draft_id: int,
    db: Session = Depends(get_db),
):
    draft = db.get(ListingDraft, draft_id)

    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Чернетку не знайдено.",
        )

    try:
        db.delete(draft)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося видалити чернетку.",
        ) from None



@router.get("/{draft_id}")
def get_draft_by_id(
    draft_id: int,
    db: Session = Depends(get_db),
):
    draft = db.get(ListingDraft, draft_id)

    if draft is None:
        raise HTTPException(
            status_code=404,
            detail="Чернетку не знайдено.",
        )

    return draft
