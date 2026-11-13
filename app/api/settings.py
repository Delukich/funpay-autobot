
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import AppSettings
from app.services import funpay_session
from app.services.publish_pacing import limits as publish_limits
from app.db.session import get_db

from app.core.config import settings
from app.integrations.funpay.client import FunPayClient
from app.integrations.telegram import TelegramError
from app.services.notifications import send_telegram, telegram_configured
from app.api.market import OfferFilterRead
from app.api.schemas import serialize_subcategory
from app.services.funpay_categories import (
    get_subcategory_with_game,
    require_active_subcategory,
)

router = APIRouter(prefix="/api/settings", tags=["Settings"])



class CommissionUpdate(BaseModel):
    commission_percent: Decimal = Field(ge=0, le=100)


class CommissionRead(BaseModel):
    commission_percent: Decimal
    model_config = ConfigDict(from_attributes=True)


def get_or_create_settings(db: Session) -> AppSettings:
    settings = db.get(AppSettings, 1)

    if settings is None:
        settings = AppSettings(
            id=1,
            commission_percent=Decimal("0.00"),
        )
        db.add(settings)
        db.commit()
        db.refresh(settings)

    return settings


@router.get("/commission", response_model=CommissionRead)
def get_commission(db: Session = Depends(get_db)):
    return get_or_create_settings(db)


@router.put("/commission", response_model=CommissionRead)
def update_commission(
    data: CommissionUpdate,
    db: Session = Depends(get_db),
):
    settings = get_or_create_settings(db)
    settings.commission_percent = data.commission_percent

    try:
        db.commit()
        db.refresh(settings)
        return settings
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося зберегти налаштування комісії.",
        ) from None
@router.get("/funpay/session")
def get_funpay_session():
    """Last known login state of the FunPay session (no request to FunPay)."""
    return funpay_session.status()


@router.get("/funpay/status")
def get_funpay_status():
    if not settings.FUNPAY_GOLDEN_KEY:
        return {
            "configured": False,
            "authenticated": False,
            "user_id": None,
            "locale": None,
            "message": "Ключ FunPay не налаштовано в .env.",
        }

    try:
        with FunPayClient(settings.FUNPAY_GOLDEN_KEY) as client:
            account = client.get_account_info()
        funpay_session.record(account.authenticated)

        return {
            "configured": True,
            "authenticated": account.authenticated,
            "user_id": account.user_id,
            "locale": account.locale,
            "message": (
                "З'єднання з FunPay успішне."
                if account.authenticated
                else "Не вдалося підтвердити авторизацію FunPay."
            ),
        }
    except Exception:
        return {
            "configured": True,
            "authenticated": False,
            "user_id": None,
            "locale": None,
            "message": "Перевірка FunPay не вдалася. Перевір ключ і доступність сервісу.",
        }


@router.get("/telegram/status")
def get_telegram_status():
    return {"configured": telegram_configured()}


@router.post("/telegram/test")
def send_telegram_test():
    try:
        send_telegram("FunPay AutoBot: тестове повідомлення. Сповіщення працюють.")
    except TelegramError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from None
    return {"sent": True}


class MarketCategoryUpdate(BaseModel):
    category_id: int | None = Field(default=None, gt=0)


@router.get("/market-category")
def get_market_category(db: Session = Depends(get_db)):
    category_id = get_or_create_settings(db).market_category_id
    item = get_subcategory_with_game(db, category_id) if category_id else None
    return {"category": serialize_subcategory(item) if item else None}


@router.put("/market-category")
def update_market_category(data: MarketCategoryUpdate, db: Session = Depends(get_db)):
    if data.category_id is not None:
        try:
            require_active_subcategory(db, data.category_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from None

    app_settings = get_or_create_settings(db)
    app_settings.market_category_id = data.category_id
    db.commit()
    return get_market_category(db)


@router.get("/market-filters")
def get_market_filters(db: Session = Depends(get_db)):
    return {"filters": get_or_create_settings(db).market_filters or {}}


@router.put("/market-filters")
def update_market_filters(data: OfferFilterRead, db: Session = Depends(get_db)):
    data.to_filter().validate()
    app_settings = get_or_create_settings(db)
    app_settings.market_filters = data.model_dump(mode="json")
    db.commit()
    return get_market_filters(db)


@router.get("/background")
def get_background_status(db: Session = Depends(get_db)):
    """Which background jobs run (.env ones are read at startup)."""

    pacing = publish_limits(db)

    return {
        "auto_copy": get_or_create_settings(db).auto_copy_enabled,
        "pacing": {
            "min_delay_seconds": round(pacing.min_delay_seconds),
            "max_delay_seconds": round(pacing.max_delay_seconds),
            "daily_limit": pacing.daily_limit,
        },
        "publication_worker": settings.PUBLICATION_WORKER_ENABLED,
        "monitor": settings.MONITOR_ENABLED,
        "monitor_interval_minutes": settings.MONITOR_INTERVAL_MINUTES,
        "telegram": telegram_configured(),
    }
