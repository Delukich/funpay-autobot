
from collections.abc import Generator
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import AppSettings
from app.db.session import SessionLocal

from app.core.config import settings
from app.integrations.funpay.client import FunPayClient
from app.integrations.telegram import TelegramError
from app.services.notifications import send_telegram, telegram_configured

router = APIRouter(prefix="/api/settings", tags=["Settings"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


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
