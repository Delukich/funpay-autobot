import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.schemas import (
    GameResponse,
    SubcategoryResponse,
    serialize_subcategory,
)
from app.api.deps import funpay_client
from app.core.errors import ServiceError
from app.db.session import get_db
from app.db.models.category import CATEGORY_KIND_LOTS
from app.services.funpay_publisher import funpay_errors
from app.services.funpay_categories import (
    CategorySyncError,
    get_catalog_stats,
    get_subcategory_with_game,
    search_funpay_games,
    search_funpay_subcategories,
    sync_funpay_categories,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/categories", tags=["categories"])



class OfferFormFieldResponse(BaseModel):
    name: str
    kind: str
    label: str | None
    options: list[tuple[str, str]]


class OfferFormResponse(BaseModel):
    currency: str | None
    fields: list[OfferFormFieldResponse]


class CatalogStatsResponse(BaseModel):
    games: int
    subcategories: int
    inactive_subcategories: int
    synced_at: datetime | None


class CategorySyncResponse(BaseModel):
    games: int
    subcategories: int
    created: int
    updated: int
    deactivated: int
    source: str = "FunPay homepage"


@router.get("", response_model=list[SubcategoryResponse])
def get_categories(
    q: str | None = Query(default=None, max_length=200),
    game_id: int | None = Query(default=None, gt=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    items = search_funpay_subcategories(
        db,
        query=q,
        game_id=game_id,
        limit=limit,
    )
    return [serialize_subcategory(item) for item in items]


@router.get("/games", response_model=list[GameResponse])
def get_games(
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    return search_funpay_games(db, query=q, limit=limit)


@router.get("/stats", response_model=CatalogStatsResponse)
def get_stats(db: Session = Depends(get_db)):
    stats = get_catalog_stats(db)
    return CatalogStatsResponse(
        games=stats.games,
        subcategories=stats.subcategories,
        inactive_subcategories=stats.inactive_subcategories,
        synced_at=stats.synced_at,
    )


@router.get("/{category_id}", response_model=SubcategoryResponse)
def get_category(category_id: int, db: Session = Depends(get_db)):
    item = get_subcategory_with_game(db, category_id)

    if item is None:
        raise HTTPException(
            status_code=404,
            detail="Підкатегорію не знайдено.",
        )

    return serialize_subcategory(item)


@router.get("/{category_id}/offer-form", response_model=OfferFormResponse)
def get_category_offer_form(category_id: int, db: Session = Depends(get_db)):
    """Category-specific FunPay offer fields, loaded live from FunPay."""

    item = get_subcategory_with_game(db, category_id)

    if item is None:
        raise HTTPException(status_code=404, detail="Підкатегорію не знайдено.")

    if item.subcategory.kind != CATEGORY_KIND_LOTS:
        raise HTTPException(
            status_code=422,
            detail="Форма лота доступна лише для категорій лотів, не для валюти.",
        )

    with funpay_client() as client, funpay_errors():
        form = client.get_offer_form(item.subcategory.funpay_id)

    return OfferFormResponse(
        currency=form.currency,
        fields=[
            OfferFormFieldResponse(
                name=field.name,
                kind=field.kind,
                label=field.label,
                options=[option for option in field.options if option[0]],
            )
            for field in form.extra_fields
        ],
    )


@router.post("/sync", response_model=CategorySyncResponse)
def sync_categories(db: Session = Depends(get_db)):
    try:
        with funpay_client() as client:
            result = sync_funpay_categories(db, client)
    except CategorySyncError as exc:
        logger.warning(
            "FunPay category synchronization was rejected (HTTP %s).",
            exc.status_code,
        )
        raise
    except ServiceError:
        raise
    except Exception as exc:
        logger.exception("Failed to synchronize FunPay categories")
        raise HTTPException(
            status_code=502,
            detail="Не вдалося отримати каталог із FunPay. "
            "Перевір з'єднання та спробуй пізніше.",
        ) from exc

    return CategorySyncResponse(
        games=result.games,
        subcategories=result.subcategories,
        created=result.created,
        updated=result.updated,
        deactivated=result.deactivated,
    )
