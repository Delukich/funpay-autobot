import time
from datetime import date, datetime
from decimal import Decimal

import httpx
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import funpay_client
from app.db.session import get_db
from app.services.account import build_overview
from app.services.funpay_publisher import TransientPublishError, funpay_errors
from app.services.notifications import notify

router = APIRouter(prefix="/api/overview", tags=["Overview"])

# Right after the server starts, FunPay often answers 429 (too many requests)
# because the background jobs ask it at the same time. A short wait is enough.
RATE_LIMIT_RETRY_DELAYS = (3.0, 6.0)


class BalanceRead(BaseModel):
    amount: Decimal
    currency: str


class ProfileRead(BaseModel):
    rating: Decimal | None
    reviews: int
    registered: date | None


class DayRead(BaseModel):
    date: date
    count: int
    sum: Decimal


class CategoryRead(BaseModel):
    category: str
    count: int
    sum: Decimal
    average: Decimal


class OrderRead(BaseModel):
    order_id: str
    status: str
    title: str
    category: str
    buyer: str
    price: Decimal | None
    currency: str | None
    sale_date: date | None
    url: str


class OverviewRead(BaseModel):
    balances: list[BalanceRead]
    profile: ProfileRead
    offers: dict[str, int]
    queue: dict[str, int]
    sales_count: int
    sales_paid: int
    sales_currency: str | None
    series: list[DayRead]
    window_sum: Decimal
    categories: list[CategoryRead]
    recent: list[OrderRead]
    updated_at: datetime
    cached: bool


@router.get("", response_model=OverviewRead)
def get_overview(refresh: bool = Query(default=False), db: Session = Depends(get_db)):
    """Balance, rating, own offers, queue and sales. Cached for 3 minutes."""

    with funpay_client() as client:
        for delay in (*RATE_LIMIT_RETRY_DELAYS, None):
            try:
                with funpay_errors():
                    overview = build_overview(db, client, refresh=refresh, notify=notify)
                break
            except TransientPublishError as exc:
                cause = exc.__cause__
                limited = isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code == 429
                if not limited or delay is None:
                    raise
                time.sleep(delay)

    return OverviewRead.model_validate(
        {**overview.__dict__, "updated_at": datetime.fromtimestamp(overview.updated_at)},
        from_attributes=True,
    )
