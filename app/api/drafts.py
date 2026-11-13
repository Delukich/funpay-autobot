
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import funpay_client
from app.services.funpay_publisher import funpay_errors
from app.services.offer_source import load_own_offer
from app.services.ai_text import AITextError, rewrite_listing_text
from app.services.app_settings import funpay_currency
from app.services.drafts import delete_draft_with_history
from app.api.schemas import SubcategoryResponse, serialize_subcategory
from app.db.models import ListingDraft, ListingTemplate, Product, Publication
from app.db.models.publication import PUBLICATION_ACTIVE_STATUSES
from app.db.session import get_db
from app.services.drafts import (
    TITLE_MAX_LENGTH,
    DraftValidationError,
    check_subcategory,
    draft_defaults_from_product,
    ensure_ready_for_publication,
    get_readiness_errors,
)
from app.services.funpay_categories import (
    get_subcategory_with_game,
    require_active_subcategory,
)
from app.db.models.category import CATEGORY_KIND_LOTS
from app.services.templates import render_template

router = APIRouter(prefix="/api/drafts", tags=["Drafts"])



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

    cleaned = {}

    for name, item in value.items():
        if item is None:
            continue

        if isinstance(item, bool):
            cleaned[str(name)] = item
            continue

        text = str(item).strip()
        if text:
            cleaned[str(name)] = text

    return cleaned or None


class DraftOfferFields(BaseModel):
    """FunPay offer fields shared by create and update."""

    payment_msg: str | None = None
    payment_msg_en: str | None = None
    images: str | None = None
    auto_delivery_enabled: bool = False
    title_en: str | None = Field(default=None, max_length=TITLE_MAX_LENGTH)
    description_en: str | None = None
    amount: int | None = Field(default=None, ge=1, le=1_000_000)
    extra_fields: dict[str, str | int | bool | None] | None = None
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

    @field_validator(
        "title_en",
        "description_en",
        "payment_msg",
        "payment_msg_en",
        "images",
        mode="before",
    )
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


class DraftRewriteRequest(BaseModel):
    language: Literal["ru", "en"]
    # Current (possibly unsaved) texts from the editor; the saved ones by default.
    title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=20000)


class DraftRewriteResponse(BaseModel):
    title: str
    description: str

class OwnOfferDraftCreate(BaseModel):
    category_id: int = Field(gt=0)
    offer_id: int = Field(gt=0)


class DraftRead(BaseModel):
    id: int
    product_id: int | None
    title: str
    description: str
    title_en: str | None
    description_en: str | None
    price: Decimal | None
    amount: int | None
    extra_fields: dict[str, str | int | bool] | None
    auto_delivery_items: str | None
    funpay_subcategory_id: int | None
    category: SubcategoryResponse | None
    status: str
    readiness_errors: list[str]
    source_offer_id: int | None
    # "competitor" (copied lot) or "own" (imported from my FunPay lot).
    source_kind: str | None
    # FunPay account currency (draft prices are always in it); None if unknown yet.
    price_currency: str | None
    payment_msg: str | None
    payment_msg_en: str | None
    images: str | None
    auto_delivery_enabled: bool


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
        source_offer_id=draft.source_offer_id,
        source_kind=draft.source_kind,
        price_currency=funpay_currency(db),
        payment_msg=draft.payment_msg,
        payment_msg_en=draft.payment_msg_en,
        images=draft.images,
        auto_delivery_enabled=draft.auto_delivery_enabled,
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

@router.post(
    "/from-own-offer",
    response_model=DraftRead,
    status_code=status.HTTP_201_CREATED,
)
def create_draft_from_own_offer(
    data: OwnOfferDraftCreate,
    db: Session = Depends(get_db),
):
    try:
        item = require_active_subcategory(db, data.category_id)
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(error),
        ) from None

    if item.subcategory.kind != CATEGORY_KIND_LOTS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Переписування доступне лише для категорій із лотами.",
        )

    with funpay_client() as client, funpay_errors():
        source = load_own_offer(
            db,
            client,
            data.category_id,
            data.offer_id,
        )

    form = source.form

    def field_value(name: str) -> str:
        item = form.get(name)
        return item.value.strip() if item is not None else ""

    def checkbox_value(name: str) -> bool:
        item = form.get(name)
        return bool(item and item.checked)

    title = field_value("fields[summary][ru]")
    description = field_value("fields[desc][ru]")

    if not title or not description:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="У вихідному лоті відсутній заголовок або опис.",
        )

    raw_price = field_value("price")
    try:
        price = Decimal(raw_price) if raw_price else source.own_offer.price
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Не вдалося прочитати ціну вихідного лота.",
        ) from None

    raw_amount = field_value("amount") or source.own_offer.amount
    try:
        amount = int(raw_amount) if raw_amount else None
    except (ValueError, TypeError):
        amount = None

    auto_delivery_enabled = checkbox_value("auto_delivery")
    secrets = field_value("secrets") if auto_delivery_enabled else ""

    extra_fields = {}

    for item in form.extra_fields:
        if item.kind == "checkbox":
            extra_fields[item.name] = item.checked
        elif item.value.strip():
            extra_fields[item.name] = item.value

    draft = ListingDraft(
        product_id=None,
        source_offer_id=source.own_offer.offer_id,
        source_kind="own",
        title=title,
        description=description,
        title_en=field_value("fields[summary][en]") or None,
        description_en=field_value("fields[desc][en]") or None,
        payment_msg=field_value("fields[payment_msg][ru]") or None,
        payment_msg_en=field_value("fields[payment_msg][en]") or None,
        images=field_value("fields[images]") or None,
        price=price,
        amount=amount,
        extra_fields=extra_fields or None,
        auto_delivery_items=secrets or None,
        auto_delivery_enabled=auto_delivery_enabled,
        funpay_subcategory_id=source.category_id,
        status="draft",
    )
    db.add(draft)

    return commit_draft(
        db,
        draft,
        "Не вдалося створити чернетку з власного лота.",
    )

@router.post(
    "/{draft_id}/rewrite",
    response_model=DraftRewriteResponse,
)
def rewrite_draft(
    draft_id: int,
    data: DraftRewriteRequest,
    db: Session = Depends(get_db),
):
    draft = get_draft_or_404(db, draft_id)

    if draft.status not in ("draft", "ready"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Опубліковану чернетку не можна переписати: зміни лот у розділі «Публікації».",
        )

    ensure_not_in_queue(db, draft)

    if data.language == "ru":
        title = draft.title
        description = draft.description
    else:
        title = draft.title_en
        description = draft.description_en
    if data.title is not None or data.description is not None:
        title, description = data.title, data.description
    if data.language == "en" and not ((title or "").strip() and (description or "").strip()):
        # No English text yet: write the English version from the main one.
        title, description = draft.title, draft.description

    if not title or not title.strip() or not description or not description.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Для цієї мови немає заголовка або опису. "
                "Спершу заповни їх і збережи чернетку."
            ),
        )

    try:
        return rewrite_listing_text(
            title=title,
            description=description,
            language=data.language,
        )
    except AITextError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(error),
        ) from None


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
        draft.payment_msg = data.payment_msg
        draft.payment_msg_en = data.payment_msg_en
        draft.images = data.images
        draft.auto_delivery_enabled = data.auto_delivery_enabled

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

    # Finished history (cancelled/failed attempts, offers already removed from
    # FunPay) is deleted with the draft; live or unresolved offers block it.
    try:
        delete_draft_with_history(db, draft)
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
