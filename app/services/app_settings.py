"""Small helpers around the single AppSettings row."""

import logging
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.orm import Session

from app.db.models import AppSettings

logger = logging.getLogger(__name__)


# FunPay prints "¤" (the generic currency sign) where it has no session to
# pick a currency for; it must never replace the real account currency.
PLACEHOLDER_CURRENCIES = frozenset({"¤"})


def remember_funpay_currency(db: Session, currency: str | None) -> None:
    """Store the FunPay account currency seen on any FunPay page (best effort).

    Offer prices on FunPay are always in the account currency, so drafts show
    their price in it.
    """
    currency = (currency or "").strip()
    if not currency or len(currency) > 10 or currency in PLACEHOLDER_CURRENCIES:
        return
    try:
        app = db.get(AppSettings, 1)
        if app is None:
            app = AppSettings(id=1)
            db.add(app)
        if app.funpay_currency != currency:
            app.funpay_currency = currency
            db.commit()
    except Exception:  # never break the real operation over a display detail
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("Could not store the FunPay currency.", exc_info=True)


def funpay_currency(db: Session) -> str | None:
    app = db.get(AppSettings, 1)
    value = app.funpay_currency if app else None
    # A placeholder saved by an older version is treated as "unknown".
    return None if value in PLACEHOLDER_CURRENCIES else value


MIN_PRICE_MULTIPLIER = Decimal("0.5")
MAX_PRICE_MULTIPLIER = Decimal("5")


def price_multiplier(db: Session) -> Decimal:
    """How much more (or less) than the competitor our copies cost; 1 = same."""
    app = db.get(AppSettings, 1)
    value = getattr(app, "copy_price_multiplier", None) if app else None
    return Decimal(value) if value else Decimal("1")


DEFAULT_MAX_PHOTOS = 3
MAX_PHOTOS_LIMIT = 10
DEFAULT_MAX_PER_SELLER = 2
MAX_PER_SELLER_LIMIT = 50
MAX_PHOTO_PAUSE_SECONDS = 120


def max_offers_per_seller(db: Session) -> int:
    """How many offers of one seller may be copied; 0 = no limit."""
    app = db.get(AppSettings, 1)
    value = getattr(app, "copy_max_per_seller", None) if app else None
    return DEFAULT_MAX_PER_SELLER if value is None else int(value)


def max_photos(db: Session) -> int:
    """How many photos of the original are moved to a copy (0 = none)."""
    app = db.get(AppSettings, 1)
    value = getattr(app, "copy_max_photos", None) if app else None
    return DEFAULT_MAX_PHOTOS if value is None else max(0, min(MAX_PHOTOS_LIMIT, int(value)))


def photo_upload_pause(db: Session) -> float:
    """Seconds between two photo uploads of one copy (UI value, else .env)."""
    from app.core.config import settings

    app = db.get(AppSettings, 1)
    value = getattr(app, "photo_upload_pause_seconds", None) if app else None
    if value is None:
        value = getattr(settings, "PHOTO_UPLOAD_PAUSE_SECONDS", 3.0)
    return max(0.0, float(value))


def copy_target_price(competitor_price: Decimal, multiplier: Decimal) -> Decimal:
    """Price for the lot form of a copy: the price seen in the original x the multiplier."""
    return (Decimal(competitor_price) * Decimal(multiplier)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
