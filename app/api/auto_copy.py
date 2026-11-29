"""Settings and status of the background auto-copy campaign."""

import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import funpay_client
from app.api.market import OfferFilterRead
from app.api.schemas import SubcategoryResponse, serialize_subcategory
from app.api.settings import get_or_create_settings, get_settings_readonly
from app.core.config import settings
from app.db.models import AutoCopyCategory
from app.db.models.auto_copy import AUTO_COPY_ACTIVE, AUTO_COPY_DONE, AUTO_COPY_ERROR
from app.db.models.category import CATEGORY_KIND_LOTS
from app.db.session import get_db
from app.services import publish_pacing
from app.services.rate_limit import DEFAULT_DELAYS, call_with_rate_limit_retry
from app.services.funpay_publisher import PublishError
from app.services.app_settings import (
    MAX_PER_SELLER_LIMIT,
    MAX_PHOTOS_LIMIT,
    MAX_PHOTO_PAUSE_SECONDS,
    MAX_PRICE_MULTIPLIER,
    MIN_PRICE_MULTIPLIER,
    funpay_currency,
    max_offers_per_seller,
    max_photos,
    photo_upload_pause,
    price_multiplier,
)
from app.services.auto_copy import (
    funpay_paused_until,
    SORT_LABELS,
    already_copied,
    common_filter,
    common_filter_data,
    common_sort,
    copied_count,
    criteria_summary,
    entry_filter,
    entry_filter_data,
    entry_sort,
    own_seller_id,
)
from app.services.funpay_publisher import funpay_errors
from app.services.market import candidate_overview
from app.services.funpay_categories import get_subcategory_with_game

# Waits before retrying a 429 from FunPay (see app/services/rate_limit.py).
RATE_LIMIT_RETRY_DELAYS = DEFAULT_DELAYS


router = APIRouter(prefix="/api/auto-copy", tags=["auto-copy"])
logger = logging.getLogger(__name__)


SortBy = Literal["strongest", "cheapest", "reviews"]


class AutoCopyCategoryRead(BaseModel):
    id: int
    category: SubcategoryResponse
    position: int
    enabled: bool
    target_count: int | None
    # Criteria and order in effect (own, or the common ones).
    filters: OfferFilterRead
    sort_by: SortBy
    # False while the category follows the common criteria / order.
    own_filters: bool
    own_sort: bool
    criteria: str
    copied_count: int
    status: str
    skipped_count: int
    last_error: str | None
    last_run_at: datetime | None
    next_try_at: datetime | None
    # What the category is doing right now (see wait_state) and until when.
    wait_kind: str | None = None
    wait_until: datetime | None = None


class PacingRead(BaseModel):
    published_last_24h: int
    daily_limit: int
    wait_seconds: int
    min_delay_seconds: float
    max_delay_seconds: float
    # False while the .env defaults apply.
    custom: bool


class PacingUpdate(BaseModel):
    min_delay_seconds: float = Field(ge=0, le=86400)
    max_delay_seconds: float = Field(ge=0, le=86400)
    daily_limit: int = Field(ge=0, le=10000, description="0 = no limit")


class CommonCriteriaRead(BaseModel):
    """Criteria and order of every category that has no own ones."""
    filters: OfferFilterRead
    sort_by: SortBy
    criteria: str
    # Categories without own criteria (they follow the common ones).
    following: int


class CommonCriteriaUpdate(BaseModel):
    filters: OfferFilterRead | None = None
    sort_by: SortBy | None = None


class AutoCopyRead(BaseModel):
    enabled: bool
    common: CommonCriteriaRead
    # The price of a copy: the price seen in the original times this.
    price_multiplier: Decimal
    # Publish a copy without photos when they cannot be moved.
    copy_without_photos: bool = False
    # Seconds between two photo uploads of one copy.
    photo_upload_pause_seconds: float = 3.0
    # How many photos of the original are moved (0 = none).
    max_photos: int = 3
    # At most this many offers of one seller are copied; 0 = no limit.
    max_offers_per_seller: int = 2
    currency: str | None
    funpay_configured: bool
    pacing: PacingRead
    sort_labels: dict[str, str]
    categories: list[AutoCopyCategoryRead]


class CandidateRead(BaseModel):
    offer_id: int
    url: str
    title: str
    seller: str
    rating: int | None
    reviews: int
    price: Decimal | None
    online: bool
    auto_delivery: bool
    # queued (will be copied, in this order) | copied | skipped | own
    state: str
    queue_number: int | None


class PreviewRead(BaseModel):
    total: int
    matched: int
    excluded: dict[str, int]
    queued: int
    criteria: str
    items: list[CandidateRead]


class MultiplierUpdate(BaseModel):
    multiplier: Decimal = Field(ge=MIN_PRICE_MULTIPLIER, le=MAX_PRICE_MULTIPLIER, decimal_places=3)


class EnabledUpdate(BaseModel):
    enabled: bool


class PhotosUpdate(BaseModel):
    copy_without_photos: bool | None = None
    photo_upload_pause_seconds: float | None = Field(default=None, ge=0, le=MAX_PHOTO_PAUSE_SECONDS)
    max_photos: int | None = Field(default=None, ge=0, le=MAX_PHOTOS_LIMIT)


class PerSellerUpdate(BaseModel):
    max_offers_per_seller: int = Field(ge=0, le=MAX_PER_SELLER_LIMIT)


class CategoryCreate(BaseModel):
    category_id: int = Field(gt=0)
    target_count: int | None = Field(default=None, ge=1, le=10000)
    # Omitted = follow the common criteria / order (changes to them apply too).
    filters: OfferFilterRead | None = None
    sort_by: SortBy | None = None


class CategoryUpdate(BaseModel):
    enabled: bool | None = None
    # Send "target_count": null to copy until FunPay's limit.
    target_count: int | None = Field(default=None, ge=1, le=10000)
    move: int | None = Field(default=None, description="-1 = up, 1 = down")
    filters: OfferFilterRead | None = None
    sort_by: SortBy | None = None
    # Resume a finished/paused category and forget skipped competitor offers.
    restart: bool = False
    # Drop the category's own criteria and order: follow the common ones.
    use_common: bool = False


def wait_state(db: Session, entry: AutoCopyCategory, app_settings) -> tuple[str | None, datetime | None]:
    """(kind, until) for an enabled category while auto-copy is on, else (None, None)."""
    now = datetime.now(timezone.utc)

    def later(value):
        if value is None:
            return None
        value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return value if value > now else None

    if not entry.enabled or not app_settings.auto_copy_enabled:
        return None, None
    if entry.status == AUTO_COPY_ERROR:
        until = later(entry.next_try_at)
        return ("auto_retry", until) if until else ("needs_attention", None)
    if entry.status != AUTO_COPY_ACTIVE:
        return None, None
    paused = funpay_paused_until()
    if paused:
        return "rate_limit", paused
    until = later(entry.next_try_at)
    if until:
        error = entry.last_error or ""
        kind = "ai" if error.startswith("AI:") else "photo_quota" if "фото" in error else "funpay"
        return kind, until
    wait = publish_pacing.wait_seconds(db)
    if wait > 0:
        return "pacing", now + timedelta(seconds=wait)
    return "ready", None


def _serialize(db: Session, entry: AutoCopyCategory) -> AutoCopyCategoryRead:
    app_settings = get_settings_readonly(db)
    wait_kind, wait_until = wait_state(db, entry, app_settings)
    return AutoCopyCategoryRead(
        id=entry.id,
        category=serialize_subcategory(get_subcategory_with_game(db, entry.category_id)),
        position=entry.position,
        enabled=entry.enabled,
        target_count=entry.target_count,
        filters=OfferFilterRead(**entry_filter_data(entry, app_settings)),
        sort_by=entry_sort(entry, app_settings),
        own_filters=entry.filters is not None,
        own_sort=entry.sort_by is not None,
        criteria=criteria_summary(entry_filter(entry, app_settings), entry_sort(entry, app_settings),
                                  funpay_currency(db)),
        copied_count=copied_count(db, entry.category_id),
        status=entry.status,
        skipped_count=len(entry.skipped_offer_ids or []),
        last_error=entry.last_error,
        last_run_at=entry.last_run_at,
        next_try_at=entry.next_try_at,
        wait_kind=wait_kind,
        wait_until=wait_until,
    )


def _common(db: Session) -> CommonCriteriaRead:
    app_settings = get_settings_readonly(db)
    # JSON "null" and SQL NULL both mean "no own criteria".
    following = sum(1 for filters in db.scalars(select(AutoCopyCategory.filters)) if filters is None)
    return CommonCriteriaRead(
        filters=OfferFilterRead(**common_filter_data(app_settings)),
        sort_by=common_sort(app_settings),
        criteria=criteria_summary(common_filter(app_settings), common_sort(app_settings), funpay_currency(db)),
        following=following,
    )


def _reopen_exhausted(entries) -> None:
    """New criteria may find offers again in a category that ran out of them."""
    for entry in entries:
        if entry.status == "exhausted":
            entry.status = AUTO_COPY_ACTIVE
            entry.last_error = None


def _entries(db: Session) -> list[AutoCopyCategory]:
    return list(db.scalars(
        select(AutoCopyCategory).order_by(AutoCopyCategory.position, AutoCopyCategory.id)
    ))


def _get_entry(db: Session, entry_id: int) -> AutoCopyCategory:
    entry = db.get(AutoCopyCategory, entry_id)
    if entry is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Категорію не знайдено.")
    return entry


@router.get("", response_model=AutoCopyRead)
def get_auto_copy(db: Session = Depends(get_db)):
    app_settings = get_settings_readonly(db)
    current = publish_pacing.limits(db)
    return AutoCopyRead(
        enabled=app_settings.auto_copy_enabled,
        common=_common(db),
        price_multiplier=price_multiplier(db),
        copy_without_photos=bool(app_settings.copy_without_photos_on_failure),
        photo_upload_pause_seconds=photo_upload_pause(db),
        max_photos=max_photos(db),
        max_offers_per_seller=max_offers_per_seller(db),
        currency=funpay_currency(db),
        funpay_configured=bool(settings.FUNPAY_GOLDEN_KEY),
        pacing=PacingRead(
            published_last_24h=publish_pacing.saves_last_24h(db),
            daily_limit=current.daily_limit,
            wait_seconds=int(publish_pacing.wait_seconds(db)),
            min_delay_seconds=current.min_delay_seconds,
            max_delay_seconds=current.max_delay_seconds,
            custom=current.from_ui,
        ),
        sort_labels=SORT_LABELS,
        categories=[_serialize(db, entry) for entry in _entries(db)],
    )


@router.put("/enabled", response_model=AutoCopyRead)
def set_enabled(data: EnabledUpdate, db: Session = Depends(get_db)):
    app_settings = get_or_create_settings(db)
    app_settings.auto_copy_enabled = data.enabled
    db.commit()
    return get_auto_copy(db)


@router.put("/common", response_model=AutoCopyRead)
def set_common_criteria(data: CommonCriteriaUpdate, db: Session = Depends(get_db)):
    """Criteria / order of every category that has no own ones (applies to them at once)."""
    app_settings = get_or_create_settings(db)
    if data.filters is not None:
        data.filters.to_filter().validate()
        app_settings.auto_copy_filters = data.filters.model_dump(mode="json")
    if data.sort_by is not None:
        app_settings.auto_copy_sort = data.sort_by
    _reopen_exhausted(entry for entry in _entries(db) if entry.filters is None or entry.sort_by is None)
    db.commit()
    return get_auto_copy(db)


@router.put("/price-multiplier", response_model=AutoCopyRead)
def set_price_multiplier(data: MultiplierUpdate, db: Session = Depends(get_db)):
    """Price of new copies = the price seen in the original x multiplier (every way of copying)."""
    app_settings = get_or_create_settings(db)
    app_settings.copy_price_multiplier = None if data.multiplier == 1 else data.multiplier
    db.commit()
    return get_auto_copy(db)


@router.put("/photos", response_model=AutoCopyRead)
def set_photos(data: PhotosUpdate, db: Session = Depends(get_db)):
    """Photos of copies: publish without them on failure, pause between uploads."""
    app_settings = get_or_create_settings(db)
    if data.copy_without_photos is not None:
        app_settings.copy_without_photos_on_failure = data.copy_without_photos
    if data.photo_upload_pause_seconds is not None:
        app_settings.photo_upload_pause_seconds = data.photo_upload_pause_seconds
    if data.max_photos is not None:
        app_settings.copy_max_photos = data.max_photos
    db.commit()
    return get_auto_copy(db)


@router.put("/per-seller", response_model=AutoCopyRead)
def set_per_seller(data: PerSellerUpdate, db: Session = Depends(get_db)):
    """At most this many offers of one seller are copied (0 = no limit)."""
    app_settings = get_or_create_settings(db)
    app_settings.copy_max_per_seller = data.max_offers_per_seller
    # A higher limit can give exhausted categories new candidates.
    _reopen_exhausted(_entries(db))
    db.commit()
    return get_auto_copy(db)


@router.put("/pacing", response_model=AutoCopyRead)
def set_pacing(data: PacingUpdate, db: Session = Depends(get_db)):
    """Pause range between offers and the 24-hour limit, for every way of publishing."""
    if data.min_delay_seconds > data.max_delay_seconds:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Мінімальна пауза не може бути більшою за максимальну.",
        )
    app_settings = get_or_create_settings(db)
    app_settings.publish_min_delay_seconds = data.min_delay_seconds
    app_settings.publish_max_delay_seconds = data.max_delay_seconds
    app_settings.publish_daily_limit = data.daily_limit
    db.commit()
    return get_auto_copy(db)


@router.delete("/pacing", response_model=AutoCopyRead)
def reset_pacing(db: Session = Depends(get_db)):
    """Go back to the .env defaults."""
    app_settings = get_or_create_settings(db)
    app_settings.publish_min_delay_seconds = None
    app_settings.publish_max_delay_seconds = None
    app_settings.publish_daily_limit = None
    db.commit()
    return get_auto_copy(db)


@router.post("/categories", response_model=AutoCopyRead, status_code=status.HTTP_201_CREATED)
def add_category(data: CategoryCreate, db: Session = Depends(get_db)):
    item = get_subcategory_with_game(db, data.category_id)
    if item is None or item.subcategory.kind != CATEGORY_KIND_LOTS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Автокопіювання доступне лише для категорій лотів.",
        )
    if db.scalar(select(AutoCopyCategory.id).where(AutoCopyCategory.category_id == data.category_id)):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ця категорія вже в списку.")
    position = (db.scalar(select(func.max(AutoCopyCategory.position))) or 0) + 1
    if data.filters is not None:
        data.filters.to_filter().validate()
    db.add(AutoCopyCategory(
        category_id=data.category_id, target_count=data.target_count, position=position,
        filters=data.filters.model_dump(mode="json") if data.filters is not None else None,
        sort_by=data.sort_by,
    ))
    get_or_create_settings(db)
    db.commit()
    return get_auto_copy(db)


@router.patch("/categories/{entry_id}", response_model=AutoCopyRead)
def update_category(entry_id: int, data: CategoryUpdate, db: Session = Depends(get_db)):
    entry = _get_entry(db, entry_id)
    if data.enabled is not None:
        entry.enabled = data.enabled
    if "target_count" in data.model_fields_set:
        entry.target_count = data.target_count
        if entry.status == AUTO_COPY_DONE:
            # A higher target re-opens a finished category.
            entry.status = AUTO_COPY_ACTIVE
    if data.filters is not None or data.sort_by is not None:
        if data.filters is not None:
            data.filters.to_filter().validate()
            entry.filters = data.filters.model_dump(mode="json")
        if data.sort_by is not None:
            entry.sort_by = data.sort_by
        _reopen_exhausted([entry])
    if data.use_common:
        entry.filters = None
        entry.sort_by = None
        _reopen_exhausted([entry])
    if data.restart:
        entry.status = AUTO_COPY_ACTIVE
        entry.skipped_offer_ids = None
        entry.save_failures = 0
        entry.last_error = None
        entry.next_try_at = None
    if data.move in (-1, 1):
        entries = _entries(db)
        index = next(i for i, item in enumerate(entries) if item.id == entry.id)
        other = index + data.move
        if 0 <= other < len(entries):
            entries[index], entries[other] = entries[other], entries[index]
            for position, item in enumerate(entries, start=1):
                item.position = position
    get_or_create_settings(db)
    db.commit()
    return get_auto_copy(db)


@router.delete("/categories/{entry_id}", response_model=AutoCopyRead)
def delete_category(entry_id: int, db: Session = Depends(get_db)):
    db.delete(_get_entry(db, entry_id))
    get_or_create_settings(db)
    db.commit()
    return get_auto_copy(db)


@router.get("/categories/{entry_id}/preview", response_model=PreviewRead)
def preview_category(
    entry_id: int,
    limit: int = Query(default=15, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Which competitor offers would be copied next, in order (reads FunPay)."""
    entry = _get_entry(db, entry_id)
    app_settings = get_settings_readonly(db)
    filters = entry_filter(entry, app_settings)
    sort = entry_sort(entry, app_settings)
    try:
        with funpay_client() as client:
            overview, own = call_with_rate_limit_retry(
                lambda: (candidate_overview(db, client, entry.category_id, filters, sort,
                                            per_seller=max_offers_per_seller(db)),
                         own_seller_id(client)),
                RATE_LIMIT_RETRY_DELAYS,
            )
    except PublishError as exc:
        logger.warning(
            "Auto-copy preview failed for category %s (%s): %s",
            entry.category_id,
            type(exc).__name__,
            exc.diagnostic_detail(),
        )
        raise
    copied = already_copied(db, entry.category_id)
    skipped = set(entry.skipped_offer_ids or [])

    items, queued = [], 0
    for offer in overview.ranked:
        if own and offer.seller_id == own:
            state = "own"
        elif offer.offer_id in copied:
            state = "copied"
        elif offer.offer_id in skipped:
            state = "skipped"
        else:
            state = "queued"
            queued += 1
        if len(items) < limit:
            items.append(CandidateRead(
                offer_id=offer.offer_id, url=offer.url, title=offer.title, seller=offer.seller,
                rating=offer.rating, reviews=offer.reviews, price=offer.price,
                online=offer.online, auto_delivery=offer.auto_delivery, state=state,
                queue_number=queued if state == "queued" else None,
            ))
    return PreviewRead(
        total=overview.total, matched=overview.matched, excluded=overview.excluded,
        queued=queued, criteria=criteria_summary(filters, sort, funpay_currency(db)), items=items,
    )
