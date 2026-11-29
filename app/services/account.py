"""Seller overview: balance, rating, own offers, sales; sales monitoring."""

import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services import funpay_session
from app.services.app_settings import remember_funpay_currency
from app.db.models import FunPayOrder, Publication
from app.db.models.publication import (
    OFFER_STATE_ACTIVE,
    OFFER_STATE_DELETED,
    OFFER_STATE_INACTIVE,
    OFFER_STATE_MISSING,
)
from app.integrations.funpay.account import (
    Balance,
    Sale,
    SellerProfile,
    parse_balances,
    parse_profile,
    parse_sales,
)
from app.integrations.funpay.client import FunPayClient
from app.services.funpay_offers import sync_offer_states, tracked_publications

SERIES_DAYS = 14
CACHE_SECONDS = 180

Notify = Callable[[str], None]


@dataclass(frozen=True)
class OrdersSyncResult:
    seen: int
    new: int
    new_paid: int
    baseline: bool  # first sync: existing sales are stored without alerts


def _money(value: Decimal | None, currency: str | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f} {currency or ''}".strip()


def sync_orders(
    db: Session,
    sales: list[Sale],
    notify: Notify | None = None,
) -> OrdersSyncResult:
    """Store sales from FunPay and report new paid orders.

    On the very first sync all current sales are saved silently, so only
    orders that appear later are reported.
    """

    known = {order.order_id: order for order in db.scalars(select(FunPayOrder))}
    baseline = not known
    new = new_paid = 0

    for sale in sales:
        order = known.get(sale.order_id)
        if order is None:
            order = FunPayOrder(order_id=sale.order_id, url=sale.url)
            db.add(order)
            new += 1
            if sale.status == "paid" and not baseline:
                new_paid += 1
                if notify is not None:
                    notify(
                        f"💰 Нове замовлення #{sale.order_id}: {sale.title or sale.category}\n"
                        f"Сума: {_money(sale.price, sale.currency)}, покупець: {sale.buyer or '—'}\n"
                        f"{sale.url}"
                    )
        order.status = sale.status
        order.title = sale.title[:500]
        order.category = sale.category[:255]
        order.buyer = sale.buyer[:100]
        order.price = sale.price
        order.currency = sale.currency
        order.sale_date = sale.date
        order.url = sale.url

    db.commit()
    return OrdersSyncResult(seen=len(sales), new=new, new_paid=new_paid, baseline=baseline)


# Pause between the monitor's "my offers" pages (one per category).
MONITOR_PAGE_PAUSE_SECONDS = 2.0


def check_offers(db: Session, client: FunPayClient, notify: Notify | None = None) -> int:
    """Refresh own offers' states; report offers that disappeared from FunPay."""

    before = {publication.id: publication.offer_state for publication in tracked_publications(db)}
    sync_offer_states(db, client, pause_seconds=MONITOR_PAGE_PAUSE_SECONDS)

    gone = [
        publication
        for publication in tracked_publications(db)
        if publication.offer_state == OFFER_STATE_MISSING
        and before.get(publication.id) != OFFER_STATE_MISSING
    ]
    if notify is not None:
        for publication in gone:
            notify(
                f"⚠️ Лот #{publication.funpay_offer_id} зник із FunPay "
                f"(завдання #{publication.id}). Перевір його."
            )
    return len(gone)


@dataclass
class Overview:
    balances: list[Balance]
    profile: SellerProfile
    offers: dict[str, int]
    queue: dict[str, int]
    sales_count: int
    sales_paid: int
    sales_currency: str | None
    series: list[dict]
    window_sum: Decimal
    categories: list[dict]
    recent: list[FunPayOrder] = field(default_factory=list)
    updated_at: float = 0.0
    cached: bool = False


_cache: tuple[float, "Overview"] | None = None


def read_overview_snapshot(db: Session) -> Overview:
    """Return cached or database-backed overview data without external calls or writes."""

    if _cache is not None:
        return replace(
            _cache[1],
            offers=offer_counts(db),
            queue=queue_counts(db),
            cached=True,
        )

    orders = list(db.scalars(select(FunPayOrder).order_by(FunPayOrder.sale_date.desc().nulls_last())))
    series, window_sum, categories = sales_summary(orders, date.today())
    return Overview(
        balances=[],
        profile=SellerProfile(rating=None, reviews=0, registered=None),
        offers=offer_counts(db),
        queue=queue_counts(db),
        sales_count=len(orders),
        sales_paid=sum(order.status == "paid" for order in orders),
        sales_currency=next((order.currency for order in orders if order.currency), None),
        series=series,
        window_sum=window_sum,
        categories=categories,
        recent=orders[:10],
        updated_at=0.0,
        cached=True,
    )


def offer_counts(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(Publication.offer_state, func.count())
        .where(Publication.status == "published", Publication.funpay_offer_id.is_not(None))
        .group_by(Publication.offer_state)
    ).all()
    counts = {state or "unknown": count for state, count in rows}
    return {
        "active": counts.get(OFFER_STATE_ACTIVE, 0),
        "inactive": counts.get(OFFER_STATE_INACTIVE, 0),
        "missing": counts.get(OFFER_STATE_MISSING, 0),
        "deleted": counts.get(OFFER_STATE_DELETED, 0),
        "unknown": counts.get("unknown", 0),
    }


def queue_counts(db: Session) -> dict[str, int]:
    rows = db.execute(select(Publication.status, func.count()).group_by(Publication.status)).all()
    return dict(Counter({status: count for status, count in rows}))


def sales_summary(orders: list[FunPayOrder], today: date) -> tuple[list[dict], Decimal, list[dict]]:
    by_day: dict[date, dict] = defaultdict(lambda: {"count": 0, "sum": Decimal("0")})
    by_category: dict[str, dict] = defaultdict(lambda: {"count": 0, "sum": Decimal("0")})
    start = today - timedelta(days=SERIES_DAYS - 1)

    for order in orders:
        price = order.price or Decimal("0")
        category = order.category or "Інше"
        by_category[category]["count"] += 1
        by_category[category]["sum"] += price
        if order.sale_date and order.sale_date >= start:
            by_day[order.sale_date]["count"] += 1
            by_day[order.sale_date]["sum"] += price

    series = [
        {
            "date": (start + timedelta(days=offset)).isoformat(),
            "count": by_day[start + timedelta(days=offset)]["count"],
            "sum": by_day[start + timedelta(days=offset)]["sum"],
        }
        for offset in range(SERIES_DAYS)
    ]
    categories = sorted(
        (
            {"category": name, "count": value["count"], "sum": value["sum"],
             "average": (value["sum"] / value["count"]).quantize(Decimal("0.01"))}
            for name, value in by_category.items()
        ),
        key=lambda row: (-row["sum"], -row["count"]),
    )[:10]
    return series, sum((day["sum"] for day in series), Decimal("0")), categories


def build_overview(
    db: Session,
    client: FunPayClient,
    refresh: bool = False,
    notify: Notify | None = None,
) -> Overview:
    global _cache
    if not refresh and _cache and time.time() - _cache[0] < CACHE_SECONDS:
        overview = _cache[1]
        overview.cached = True
        # Local numbers change with every action, so they are always fresh.
        overview.offers = offer_counts(db)
        overview.queue = queue_counts(db)
        return overview

    account = client.get_account_info()
    funpay_session.record(account.authenticated)
    balances = parse_balances(client.get_balance_page())
    profile = parse_profile(client.get_profile_page(account.user_id))
    sync_orders(db, parse_sales(client.get_sales_page()), notify)

    orders = list(db.scalars(select(FunPayOrder).order_by(FunPayOrder.sale_date.desc().nulls_last())))
    series, window_sum, categories = sales_summary(orders, date.today())

    if balances:
        remember_funpay_currency(db, balances[0].currency)
    overview = Overview(
        balances=balances,
        profile=profile,
        offers=offer_counts(db),
        queue=queue_counts(db),
        sales_count=len(orders),
        sales_paid=sum(order.status == "paid" for order in orders),
        sales_currency=next((order.currency for order in orders if order.currency), None),
        series=series,
        window_sum=window_sum,
        categories=categories,
        recent=orders[:10],
        updated_at=time.time(),
    )
    _cache = (time.time(), overview)
    return overview
