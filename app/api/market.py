import logging
import time
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services.ai_text import AITextError, rewrite_listing_bilingual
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
from app.services.competitor_copy import copy_and_publish_source_offer
from app.services.pricing import seller_price_for
from app.services.app_settings import copy_target_price, price_multiplier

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
    amount: str | None = None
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
    # Price for our copy so buyers see the competitor's price (None if FunPay
    # could not calculate it right now).
    seller_price: Decimal | None = None
    # What buyers will pay for our copy (competitor price x multiplier).
    target_price: Decimal | None = None
    price_multiplier: Decimal = Decimal("1")

class SourceOfferRewriteRead(BaseModel):
    offer_id: int
    original_title: str
    ru: dict[str, str]
    en: dict[str, str]


class ListingTextIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=20000)


class CopyPublishRequest(BaseModel):
    # Texts reviewed in "Переглянути копію"; omitted = AI generates them now.
    ru: ListingTextIn
    en: ListingTextIn


class CompetitorPublishRead(BaseModel):
    publication_id: int
    offer_id: int | None
    url: str | None
    status: str
    reused: bool = False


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
        multiplier = price_multiplier(db)
        target_price = (
            copy_target_price(source.market.price, multiplier) if source.market.price else None
        )
        try:
            seller_price = seller_price_for(
                client, source.node_id, target_price, source.market.currency
            )
        except Exception:
            seller_price = None

    return SourceOfferRead(
        seller_price=seller_price,
        target_price=target_price,
        price_multiplier=multiplier,
        category_id=source.category_id,
        node_id=source.node_id,
        game=source.game,
        category=source.category,
        market=SourceMarketOfferRead.model_validate(source.market, from_attributes=True),
        detail=SourceDetailRead.model_validate(source.detail, from_attributes=True),
    )


@router.post(
    "/{category_id}/offers/{offer_id}/copy-publish",
    response_model=CompetitorPublishRead,
)
def copy_publish_offer(
    category_id: int,
    offer_id: int,
    data: CopyPublishRequest | None = None,
    db: Session = Depends(get_db),
):
    """Publish the user's own lot adapted from a competitor offer.

    With a body, the reviewed texts are published as they are (no new AI call).
    """
    texts = data.model_dump() if data is not None else None
    with funpay_client() as client, funpay_errors():
        return copy_and_publish_source_offer(db, client, category_id, offer_id, texts)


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
    suggestion = suggest_listing(
        analysis,
        product,
        data.params,
        price_strategy=data.price_strategy,
        auto_delivery=data.auto_delivery,
    )
    if data.price_strategy != "product" and suggestion.price:
        # Market prices are buyer prices (with FunPay's fee); the lot needs the
        # seller price that buyers will see as the recommended one.
        buyer_target = suggestion.price
        with funpay_client() as client, funpay_errors():
            suggestion.price = seller_price_for(
                client, analysis.node_id, buyer_target, analysis.currency
            )
        suggestion.notes.insert(0,
            f"Ціна {suggestion.price} — твоя ціна у формі FunPay; покупці побачать "
            f"≈{buyer_target} разом із комісією FunPay, як у конкурентів.")
    return suggestion


@router.post(
    "/{category_id}/offers/{offer_id}/rewrite",
    response_model=SourceOfferRewriteRead,
)
def rewrite_source_offer(
    category_id: int,
    offer_id: int,
    db: Session = Depends(get_db),
):
    """Rewrite another seller's offer locally without modifying the source."""

    with funpay_client() as client, funpay_errors():
        source = load_source_offer(db, client, category_id, offer_id)

    description = "\n\n".join(
        part for part in (
            source.detail.short_description,
            source.detail.description,
        )
        if part.strip()
    )

    if not source.market.title.strip() or not description.strip():
        raise HTTPException(
            status_code=422,
            detail="У вихідному оголошенні недостатньо тексту для переробки.",
        )

    source_data = {
        "category": source.category,
        "game": source.game,
        **source.detail.params,
    }

    try:
        texts = rewrite_listing_bilingual(
            source.market.title,
            description,
            source_data,
            deadline=time.monotonic() + settings.AI_TOTAL_TIMEOUT_SECONDS,
        )
        ru, en = texts["ru"], texts["en"]
    except AITextError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc),
        ) from exc

    return SourceOfferRewriteRead(
        offer_id=offer_id,
        original_title=source.market.title,
        ru=ru,
        en=en,
    )
