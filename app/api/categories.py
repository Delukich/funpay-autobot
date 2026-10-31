import logging
from collections.abc import Generator

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.integrations.funpay.client import FunPayClient
from app.services.funpay_categories import (
    CategorySyncError,
    SubcategoryWithGame,
    get_subcategory_with_game,
    search_funpay_games,
    search_funpay_subcategories,
    sync_funpay_categories,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/categories", tags=["categories"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class GameResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    funpay_id: int
    name: str
    region: str | None
    url: str | None
    is_active: bool


class SubcategoryResponse(BaseModel):
    id: int
    funpay_id: int
    kind: str
    name: str
    url: str | None
    is_active: bool
    game: GameResponse


class CategorySyncResponse(BaseModel):
    games: int
    subcategories: int
    created: int
    updated: int
    deactivated: int
    source: str = "FunPay homepage"


def serialize_subcategory(item: SubcategoryWithGame) -> SubcategoryResponse:
    subcategory = item.subcategory
    return SubcategoryResponse(
        id=subcategory.id,
        funpay_id=subcategory.funpay_id,
        kind=subcategory.kind,
        name=subcategory.name,
        url=subcategory.url,
        is_active=subcategory.is_active,
        game=GameResponse.model_validate(item.game),
    )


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


@router.get("/{category_id}", response_model=SubcategoryResponse)
def get_category(category_id: int, db: Session = Depends(get_db)):
    item = get_subcategory_with_game(db, category_id)

    if item is None:
        raise HTTPException(
            status_code=404,
            detail="Підкатегорію не знайдено.",
        )

    return serialize_subcategory(item)


@router.post("/sync", response_model=CategorySyncResponse)
def sync_categories(db: Session = Depends(get_db)):
    if not settings.FUNPAY_GOLDEN_KEY:
        raise HTTPException(
            status_code=503,
            detail="Ключ FunPay не налаштовано в .env.",
        )

    try:
        client = FunPayClient(settings.FUNPAY_GOLDEN_KEY)
        result = sync_funpay_categories(db, client)
    except CategorySyncError as exc:
        logger.warning("FunPay category sync rejected: %s", exc.message)
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
        ) from None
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
