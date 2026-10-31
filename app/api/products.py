
from collections.abc import Generator
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.schemas import SubcategoryResponse, serialize_subcategory
from app.db.models import AppSettings, ListingDraft, Product
from app.db.session import SessionLocal
from app.services.funpay_categories import (
    get_subcategory_with_game,
    require_active_subcategory,
)
from app.services.profit import calculate_profit

router = APIRouter(prefix="/api/products", tags=["Products"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    purchase_cost: Decimal | None = Field(default=None, ge=0)
    sale_price: Decimal | None = Field(default=None, ge=0)
    currency: str = Field(default="USD", min_length=1, max_length=10)
    is_active: bool = True
    funpay_subcategory_id: int | None = Field(default=None, gt=0)


class ProductRead(ProductCreate):
    id: int
    category: SubcategoryResponse | None = None
    commission_percent: Decimal | None = None
    commission: Decimal | None = None
    net_profit: Decimal | None = None
    profitability_percent: Decimal | None = None

    model_config = ConfigDict(from_attributes=True)



def check_product_category(
    db: Session,
    product: Product | None,
    category_id: int | None,
) -> None:
    unchanged = product is not None and product.funpay_subcategory_id == category_id
    if category_id is None or unchanged:
        return

    try:
        require_active_subcategory(db, category_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from None


def serialize_product(
    db: Session,
    product: Product,
    commission_percent: Decimal,
) -> ProductRead:
    result = ProductRead.model_validate(product)

    if product.funpay_subcategory_id is not None:
        item = get_subcategory_with_game(db, product.funpay_subcategory_id)
        if item is not None:
            result.category = serialize_subcategory(item)

    # Навіть якщо ціна не вказана, повертаємо актуальну комісію.
    result = result.model_copy(
        update={"commission_percent": commission_percent}
    )

    if product.purchase_cost is None or product.sale_price is None:
        return result

    profit = calculate_profit(
        purchase_cost=Decimal(str(product.purchase_cost)),
        sale_price=Decimal(str(product.sale_price)),
        commission_percent=commission_percent,
    )

    return result.model_copy(
        update={
            "commission": profit.commission,
            "net_profit": profit.net_profit,
            "profitability_percent": profit.profitability_percent,
        }
    )




@router.get("", response_model=list[ProductRead])
def list_products(
    is_active: bool | None = None,
    db: Session = Depends(get_db),
):
    settings = db.get(AppSettings, 1)
    commission_percent = (
        settings.commission_percent
        if settings is not None
        else Decimal("0.00")
    )

    statement = select(Product)

    if is_active is not None:
        statement = statement.where(Product.is_active == is_active)

    statement = statement.order_by(Product.id.desc())
    products = db.scalars(statement).all()

    return [
        serialize_product(db, product, commission_percent)
        for product in products
    ]




@router.post(
    "",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
)
def create_product(
    data: ProductCreate,
    db: Session = Depends(get_db),
):
    check_product_category(db, None, data.funpay_subcategory_id)

    product = Product(**data.model_dump())
    db.add(product)

    try:
        db.commit()
        db.refresh(product)
        settings = db.get(AppSettings, 1)
        commission_percent = (
            settings.commission_percent
            if settings is not None
            else Decimal("0.00")
        )
        return serialize_product(db, product, commission_percent)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося зберегти товар у базі даних.",
        ) from None


@router.put("/{product_id}", response_model=ProductRead)
def update_product(
    product_id: int,
    data: ProductCreate,
    db: Session = Depends(get_db),
):
    product = db.get(Product, product_id)

    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Товар не знайдено.",
        )

    check_product_category(db, product, data.funpay_subcategory_id)

    # Оновлюємо поля товару, не змінюючи його статус.
    update_data = data.model_dump(exclude={"is_active"})

    for field, value in update_data.items():
        setattr(product, field, value)

    try:
        db.commit()
        db.refresh(product)

        settings = db.get(AppSettings, 1)
        commission_percent = (
            settings.commission_percent
            if settings is not None
            else Decimal("0.00")
        )

        return serialize_product(db, product, commission_percent)

    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося оновити товар у базі даних.",
        ) from None


class ProductStatusUpdate(BaseModel):
    is_active: bool


@router.patch("/{product_id}/status", response_model=ProductRead)
def update_product_status(
    product_id: int,
    data: ProductStatusUpdate,
    db: Session = Depends(get_db),
):
    product = db.get(Product, product_id)

    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Товар не знайдено.",
        )

    product.is_active = data.is_active

    try:
        db.commit()
        db.refresh(product)

        settings = db.get(AppSettings, 1)
        commission_percent = (
            settings.commission_percent
            if settings is not None
            else Decimal("0.00")
        )

        return serialize_product(db, product, commission_percent)

    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося змінити статус товару.",
        ) from None


@router.delete(
    "/{product_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_product(
    product_id: int,
    db: Session = Depends(get_db),
):
    product = db.get(Product, product_id)

    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Товар не знайдено.",
        )

    # Drafts would be deleted by the CASCADE together with their history,
    # so a product with drafts can only be deactivated.
    drafts_count = db.scalar(
        select(func.count()).where(ListingDraft.product_id == product.id)
    )
    if drafts_count:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"У товару є чернетки ({drafts_count}). Видали їх або "
                "деактивуй товар замість видалення."
            ),
        )

    try:
        db.delete(product)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося видалити товар.",
        ) from None
