import logging
from collections.abc import Generator

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.db.models.category import FunPayCategory
from app.integrations.funpay.client import FunPayClient
from app.services.funpay_categories import (
    search_funpay_categories,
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


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    parent_id: int | None
    name: str
    url: str | None
    kind: str | None
    is_active: bool


class CategorySyncResponse(BaseModel):
    found: int
    created: int
    updated: int
    source: str = "FunPay homepage"
    catalog_complete: bool = False


@router.get("", response_model=list[CategoryResponse])
def get_categories(
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    return search_funpay_categories(db, query=q, limit=limit)


@router.post("/sync", response_model=CategorySyncResponse)
def sync_categories(db: Session = Depends(get_db)):
    if not settings.FUNPAY_GOLDEN_KEY:
        raise HTTPException(
            status_code=503,
            detail="FunPay golden key is not configured.",
        )

    try:
        client = FunPayClient(settings.FUNPAY_GOLDEN_KEY)
        result = sync_funpay_categories(db, client)
    except Exception as exc:
        logger.exception("Failed to synchronize FunPay categories")
        raise HTTPException(
            status_code=502,
            detail="Could not synchronize categories from FunPay.",
        ) from exc

    return result
