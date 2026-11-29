from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import funpay_client
from app.db.session import get_db
from app.services.account import build_overview, read_overview_snapshot
from app.services.rate_limit import DEFAULT_DELAYS, call_with_rate_limit_retry
from app.services.notifications import notify

router = APIRouter(prefix="/api/overview", tags=["Overview"])

# Right after the server starts, FunPay often answers 429 (too many requests)
# because the background jobs ask it at the same time. A short wait is enough.
RATE_LIMIT_RETRY_DELAYS = DEFAULT_DELAYS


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
    updated_at: datetime | None
    cached: bool


def _serialize_overview(overview):
    return OverviewRead.model_validate(
        {
            **overview.__dict__,
            "updated_at": datetime.fromtimestamp(overview.updated_at) if overview.updated_at else None,
        },
        from_attributes=True,
    )


@router.get("", response_model=OverviewRead)
def get_overview(db: Session = Depends(get_db)):
    """Return the last overview snapshot and local database counts."""

    return _serialize_overview(read_overview_snapshot(db))


@router.post("/refresh", response_model=OverviewRead)
def refresh_overview(db: Session = Depends(get_db)):
    """Explicitly refresh FunPay account data and synchronize sales."""
    with funpay_client() as client:
        overview = call_with_rate_limit_retry(
            lambda: build_overview(db, client, refresh=True, notify=notify),
            RATE_LIMIT_RETRY_DELAYS,
        )

    return _serialize_overview(overview)
