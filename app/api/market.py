import logging
from collections.abc import Generator
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import Product
from app.db.session import SessionLocal
from app.integrations.funpay.client import FunPayClient
from app.services.funpay_publisher import PublishError, funpay_errors
from app.services.market import (
    MarketAnalysis,
    MarketError,
    SellerFilter,
    analyze_category,
    suggest_listing,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/market", tags=["Market"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class PriceStatsRead(BaseModel):
    count: int
    min: Decimal | None
    p25: Decimal | None
    median: Decimal | None
    p75: Decimal | None
    max: Decimal | None


class ParamUsageRead(BaseModel):
    id: str
    label: str
    form_field: str | None
    share: float
    numeric: bool
    median: str | None
    values: list[tuple[str, str, int]]
    options: list[tuple[str, str]]


class MarketOfferRead(BaseModel):
    offer_id: int
    url: str
    title: str
    price: Decimal | None
    seller: str
    rating: int | None
    reviews: int
    online: bool
    auto_delivery: bool


class SellerFilterRead(BaseModel):
    min_rating: int | None = Field(default=None, ge=0, le=5)
    max_rating: int | None = Field(default=None, ge=0, le=5)
    min_reviews: int | None = Field(default=None, ge=0)
    max_reviews: int | None = Field(default=None, ge=0)

    def to_filter(self) -> SellerFilter:
        return SellerFilter(**self.model_dump())


class MarketAnalysisRead(BaseModel):
    category_id: int
    node_id: int
    game: str
    category: str
    currency: str | None
    total: int
    matched: int
    filters: SellerFilterRead
    regular: int
    promoted: int
    online_share: float
    auto_share: float
    top_auto_share: float
    top_emoji_share: float
    title_length: int | None
    prices: PriceStatsRead
    top_prices: PriceStatsRead
    recommended_price: Decimal | None
    competitive_price: Decimal | None
    keywords: list[tuple[str, int]]
    params: list[ParamUsageRead]
    top_offers: list[MarketOfferRead]


class SuggestRequest(BaseModel):
    product_id: int = Field(gt=0)
    params: dict[str, str] = Field(default_factory=dict)
    price_strategy: Literal["recommended", "competitive", "product"] = "recommended"
    auto_delivery: bool = False
    filters: SellerFilterRead = Field(default_factory=SellerFilterRead)


class SuggestionRead(BaseModel):
    title: str
    description: str
    price: Decimal | None
    extra_fields: dict[str, str]
    notes: list[str]
    comparable: PriceStatsRead | None


def serialize(analysis: MarketAnalysis) -> MarketAnalysisRead:
    return MarketAnalysisRead.model_validate(analysis, from_attributes=True)


def load_analysis(
    db: Session,
    category_id: int,
    refresh: bool = False,
    filters: SellerFilter | None = None,
) -> MarketAnalysis:
    if not settings.FUNPAY_GOLDEN_KEY:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ключ FunPay не налаштовано в .env.",
        )

    try:
        with FunPayClient(settings.FUNPAY_GOLDEN_KEY) as client, funpay_errors():
            return analyze_category(
                db, client, category_id, use_cache=not refresh, filters=filters
            )
    except MarketError as error:
        raise HTTPException(status_code=error.status_code, detail=error.message) from None
    except PublishError as error:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=error.message) from None


@router.get("/{category_id}/analysis", response_model=MarketAnalysisRead)
def get_analysis(
    category_id: int,
    refresh: bool = Query(default=False),
    min_rating: int | None = Query(default=None, ge=0, le=5),
    max_rating: int | None = Query(default=None, ge=0, le=5),
    min_reviews: int | None = Query(default=None, ge=0),
    max_reviews: int | None = Query(default=None, ge=0),
    db: Session = Depends(get_db),
):
    """Prices, parameters and title patterns of other sellers' offers.

    Only offers of sellers within the rating and reviews ranges are used.
    """

    filters = SellerFilter(min_rating, max_rating, min_reviews, max_reviews)
    return serialize(load_analysis(db, category_id, refresh, filters))


@router.post("/{category_id}/suggest", response_model=SuggestionRead)
def suggest(
    category_id: int,
    data: SuggestRequest,
    db: Session = Depends(get_db),
):
    """A listing for the user's product, shaped by the market analysis."""

    product = db.get(Product, data.product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Товар не знайдено.")

    analysis = load_analysis(db, category_id, filters=data.filters.to_filter())
    return suggest_listing(
        analysis,
        product,
        data.params,
        price_strategy=data.price_strategy,
        auto_delivery=data.auto_delivery,
    )
