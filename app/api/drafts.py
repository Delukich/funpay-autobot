
from collections.abc import Generator
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.schemas import SubcategoryResponse, serialize_subcategory
from app.db.models import ListingDraft, ListingTemplate, Product, Publication
from app.db.models.publication import PUBLICATION_ACTIVE_STATUSES
from app.db.session import SessionLocal
from app.services.drafts import (
    TITLE_MAX_LENGTH,
    DraftValidationError,
    check_subcategory,
    draft_defaults_from_product,
    ensure_ready_for_publication,
    get_readiness_errors,
)
from app.services.funpay_categories import get_subcategory_with_game
from app.services.templates import render_template

router = APIRouter(prefix="/api/drafts", tags=["Drafts"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def strip_required_text(value):
    if not isinstance(value, str):
        raise ValueError("Поле повинно містити текст.")

    value = value.strip()

    if not value:
        raise ValueError("Поле не може бути порожнім.")

    return value


def strip_optional_text(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Поле повинно містити текст.")
    return value.strip() or None


def clean_extra_fields(value):
    if value is None:
        return None
    cleaned = {
        str(name): str(item).strip()
        for name, item in value.items()
        if item is not None and str(item).strip()
    }
    return cleaned or None


class DraftOfferFields(BaseModel):
    """FunPay offer fields shared by create and update."""

    title_en: str | None = Field(default=None, max_length=TITLE_MAX_LENGTH)
    description_en: str | None = None
    amount: int | None = Field(default=None, ge=1, le=1_000_000)
    extra_fields: dict[str, str | int | None] | None = None
    auto_delivery_items: str | None = None

    @field_validator("auto_delivery_items", mode="before")
    @classmethod
    def clean_items(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Поле повинно містити текст.")
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        return "\n".join(lines) or None

    @field_validator("title_en", "description_en", mode="before")
    @classmethod
    def strip_en_text(cls, value):
        return strip_optional_text(value)

    @field_validator("extra_fields")
    @classmethod
    def strip_extra_fields(cls, value):
        return clean_extra_fields(value)


class DraftCreate(DraftOfferFields):
    """Omitted fields are taken from the product."""

    product_id: int = Field(gt=0)
    # Title and descriptions are rendered from the template unless sent.
    template_id: int | None = Field(default=None, gt=0)
    title: str | None = Field(default=None, max_length=TITLE_MAX_LENGTH)
    description: str | None = None
    price: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    funpay_subcategory_id: int | None = Field(default=None, gt=0)

    @field_validator("title", "description", mode="before")
    @classmethod
    def strip_text(cls, value):
        return None if value is None else strip_required_text(value)


class DraftUpdate(DraftOfferFields):
    title: str = Field(min_length=1, max_length=TITLE_MAX_LENGTH)
    description: str = Field(min_length=1)
    price: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    funpay_subcategory_id: int | None = Field(default=None, gt=0)

    @field_validator("title", "description", mode="before")
    @classmethod
    def strip_text(cls, value):
        return strip_required_text(value)


class DraftStatusUpdate(BaseModel):
    status: Literal["draft", "ready"]


class DraftRead(BaseModel):
    id: int
    product_id: int
    title: str
    description: str
    title_en: str | None
    description_en: str | None
    price: Decimal | None
    amount: int | None
    extra_fields: dict[str, str] | None
    auto_delivery_items: str | None
    funpay_subcategory_id: int | None
    category: SubcategoryResponse | None
    status: str
    readiness_errors: list[str]


def serialize_draft(db: Session, draft: ListingDraft) -> DraftRead:
    category = None
    if draft.funpay_subcategory_id is not None:
        item = get_subcategory_with_game(db, draft.funpay_subcategory_id)
        if item is not None:
            category = serialize_subcategory(item)

    return DraftRead(
        id=draft.id,
        product_id=draft.product_id,
        title=draft.title,
        description=draft.description,
        title_en=draft.title_en,
        description_en=draft.description_en,
        price=draft.price,
        amount=draft.amount,
        extra_fields=draft.extra_fields,
        auto_delivery_items=draft.auto_delivery_items,
        funpay_subcategory_id=draft.funpay_subcategory_id,
        category=category,
        status=draft.status,
        readiness_errors=get_readiness_errors(db, draft),
    )


def validation_error(error: DraftValidationError) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=" ".join(error.errors),
    )


def ensure_not_in_queue(db: Session, draft: ListingDraft) -> None:
    queued = db.scalar(
        select(Publication.id)
        .where(
            Publication.draft_id == draft.id,
            Publication.status.in_(PUBLICATION_ACTIVE_STATUSES),
        )
        .limit(1)
    )
    if queued is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Чернетка стоїть у черзі публікації. Спершу скасуй завдання.",
        )


def get_draft_or_404(db: Session, draft_id: int) -> ListingDraft:
    draft = db.get(ListingDraft, draft_id)

    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Чернетку не знайдено.",
        )

    return draft


def commit_draft(db: Session, draft: ListingDraft, error_message: str) -> DraftRead:
    try:
        db.commit()
        db.refresh(draft)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=error_message,
        ) from None

    return serialize_draft(db, draft)


@router.get("", response_model=list[DraftRead])
def list_drafts(db: Session = Depends(get_db)):
    statement = select(ListingDraft).order_by(ListingDraft.id.desc())
    return [serialize_draft(db, draft) for draft in db.scalars(statement)]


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

    values = draft_defaults_from_product(product)

    if data.template_id is not None:
        template = db.get(ListingTemplate, data.template_id)
        if template is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Шаблон не знайдено.",
            )
        category_id = data.funpay_subcategory_id or product.funpay_subcategory_id
        rendered = render_template(db, template, product, category_id)
        values.update({name: value for name, value in rendered.items() if value})

    values.update(
        data.model_dump(include=data.model_fields_set - {"product_id", "template_id"})
    )

    if not values["title"] or not values["description"]:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Вкажи заголовок і опис: у товарі їх немає.",
        )

    try:
        check_subcategory(db, values["funpay_subcategory_id"])
    except DraftValidationError as error:
        # A default category from the product may have been removed on FunPay.
        if "funpay_subcategory_id" in data.model_fields_set:
            raise validation_error(error) from None
        values["funpay_subcategory_id"] = None

    draft = ListingDraft(product_id=product.id, status="draft", **values)
    db.add(draft)

    return commit_draft(db, draft, "Не вдалося зберегти чернетку.")


@router.put("/{draft_id}", response_model=DraftRead)
def update_draft(
    draft_id: int,
    data: DraftUpdate,
    db: Session = Depends(get_db),
):
    draft = get_draft_or_404(db, draft_id)

    if draft.status not in ("draft", "ready"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Опубліковану чернетку не можна редагувати.",
        )

    ensure_not_in_queue(db, draft)

    try:
        if data.funpay_subcategory_id != draft.funpay_subcategory_id:
            check_subcategory(db, data.funpay_subcategory_id)

        draft.title = data.title
        draft.description = data.description
        draft.price = data.price
        draft.funpay_subcategory_id = data.funpay_subcategory_id
        draft.title_en = data.title_en
        draft.description_en = data.description_en
        draft.amount = data.amount
        draft.extra_fields = data.extra_fields
        draft.auto_delivery_items = data.auto_delivery_items

        # A ready draft must stay publishable after the edit.
        if draft.status == "ready":
            ensure_ready_for_publication(db, draft)
    except DraftValidationError as error:
        db.rollback()
        raise validation_error(error) from None

    return commit_draft(db, draft, "Не вдалося оновити чернетку.")


@router.patch("/{draft_id}/status", response_model=DraftRead)
def update_draft_status(
    draft_id: int,
    data: DraftStatusUpdate,
    db: Session = Depends(get_db),
):
    draft = get_draft_or_404(db, draft_id)

    if draft.status not in ("draft", "ready"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Статус опублікованої чернетки змінити не можна.",
        )

    ensure_not_in_queue(db, draft)

    if data.status == "ready":
        try:
            ensure_ready_for_publication(db, draft)
        except DraftValidationError as error:
            raise validation_error(error) from None

    draft.status = data.status

    return commit_draft(db, draft, "Не вдалося змінити статус чернетки.")


@router.delete(
    "/{draft_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_draft(
    draft_id: int,
    db: Session = Depends(get_db),
):
    draft = get_draft_or_404(db, draft_id)

    has_publications = db.scalar(
        select(Publication.id).where(Publication.draft_id == draft.id).limit(1)
    )
    if has_publications is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Чернетку не можна видалити: для неї є завдання публікації.",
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


@router.get("/{draft_id}", response_model=DraftRead)
def get_draft_by_id(
    draft_id: int,
    db: Session = Depends(get_db),
):
    return serialize_draft(db, get_draft_or_404(db, draft_id))
