import logging
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import funpay_client
from app.db.models import Product
from app.db.session import get_db
from app.services.funpay_publisher import funpay_errors
from app.services.market import (
    MarketAnalysis,
    OfferFilter,
    analyze_category,
    suggest_listing,
)
from app.services.offer_source import load_source_offer

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/market", tags=["Market"])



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


class SourceMarketOfferRead(BaseModel):
    offer_id: int
    url: str
    title: str
    price: Decimal | None
    currency: str | None
    seller: str
    seller_id: str | None
    rating: int | None
    reviews: int
    online: bool
    auto_delivery: bool
    promoted: bool
    params: dict[str, str]


class SourceDetailRead(BaseModel):
    offer_id: int | None
    seller_id: str | None
    seller: str | None
    auto_delivery: bool
    params: dict[str, str]
    short_description: str
    description: str
    images: list[str]


class SourceOfferRead(BaseModel):
    category_id: int
    node_id: int
    game: str
    category: str
    market: SourceMarketOfferRead
    detail: SourceDetailRead


class OfferFilterRead(BaseModel):
    min_rating: int | None = Field(default=None, ge=0, le=5)
    max_rating: int | None = Field(default=None, ge=0, le=5)
    min_reviews: int | None = Field(default=None, ge=0)
    max_reviews: int | None = Field(default=None, ge=0)
    online_only: bool = False
    auto_delivery_only: bool = False
    skip_rentals: bool = False
    min_price: Decimal | None = Field(default=None, ge=0)
    max_price: Decimal | None = Field(default=None, ge=0)
    seller_blocklist: str = Field(default="", max_length=20000)

    def to_filter(self) -> OfferFilter:
        return OfferFilter(**self.model_dump())


class AnalysisRequest(BaseModel):
    filters: OfferFilterRead = Field(default_factory=OfferFilterRead)
    refresh: bool = False


class MarketAnalysisRead(BaseModel):
    category_id: int
    node_id: int
    game: str
    category: str
    currency: str | None
    total: int
    matched: int
    filters: OfferFilterRead
    excluded: dict[str, int]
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
    filters: OfferFilterRead = Field(default_factory=OfferFilterRead)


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
    filters: OfferFilter | None = None,
) -> MarketAnalysis:
    with funpay_client() as client, funpay_errors():
        return analyze_category(db, client, category_id, use_cache=not refresh, filters=filters)


@router.get(
    "/{category_id}/offers/{offer_id}/source",
    response_model=SourceOfferRead,
)
def get_source_offer(
    category_id: int,
    offer_id: int,
    db: Session = Depends(get_db),
):
    """Load the market card and full details of one source offer."""

    with funpay_client() as client, funpay_errors():
        source = load_source_offer(db, client, category_id, offer_id)

    return SourceOfferRead(
        category_id=source.category_id,
        node_id=source.node_id,
        game=source.game,
        category=source.category,
        market=SourceMarketOfferRead.model_validate(source.market, from_attributes=True),
        detail=SourceDetailRead.model_validate(source.detail, from_attributes=True),
    )


@router.post("/{category_id}/analysis", response_model=MarketAnalysisRead)
def get_analysis(
    category_id: int,
    data: AnalysisRequest,
    db: Session = Depends(get_db),
):
    """Prices, parameters and title patterns of other sellers' offers.

    Only offers that pass the filter (seller rating, reviews, online,
    auto-delivery, rentals, price, blocklist) are used.
    """

    return serialize(load_analysis(db, category_id, data.refresh, data.filters.to_filter()))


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
