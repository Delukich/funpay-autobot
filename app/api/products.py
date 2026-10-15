
from collections.abc import Generator
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import AppSettings, Product
from app.db.session import SessionLocal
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


class ProductRead(ProductCreate):
    id: int
    commission_percent: Decimal | None = None
    commission: Decimal | None = None
    net_profit: Decimal | None = None
    profitability_percent: Decimal | None = None

    model_config = ConfigDict(from_attributes=True)



def serialize_product(
    product: Product,
    commission_percent: Decimal,
) -> ProductRead:
    result = ProductRead.model_validate(product)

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
        serialize_product(product, commission_percent)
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
        return serialize_product(product, commission_percent)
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

        return serialize_product(product, commission_percent)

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

        return serialize_product(product, commission_percent)

    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося змінити статус товару.",
        ) from None
