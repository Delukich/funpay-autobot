"""Dependencies shared by the API routers."""

from app.core.config import settings
from app.core.errors import ServiceError
from app.integrations.funpay.client import FunPayClient


def funpay_client() -> FunPayClient:
    """A FunPay session for one request; use it as a context manager."""

    if not settings.FUNPAY_GOLDEN_KEY:
        raise ServiceError("Ключ FunPay не налаштовано в .env.", 503)
    return FunPayClient(settings.FUNPAY_GOLDEN_KEY)


def funpay_configured() -> bool:
    return bool(settings.FUNPAY_GOLDEN_KEY)
