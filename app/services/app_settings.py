"""Small helpers around the single AppSettings row."""

import logging

from sqlalchemy.orm import Session

from app.db.models import AppSettings

logger = logging.getLogger(__name__)


def remember_funpay_currency(db: Session, currency: str | None) -> None:
    """Store the FunPay account currency seen on any FunPay page (best effort).

    Offer prices on FunPay are always in the account currency, so drafts show
    their price in it.
    """
    currency = (currency or "").strip()
    if not currency or len(currency) > 10:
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
    return app.funpay_currency if app else None
