"""Seller price vs. buyer price on FunPay.

Prices on category pages (and so every competitor price the app reads) are
what BUYERS pay: FunPay adds its fee to the seller's price. The offer form
takes the SELLER's price. Copying a competitor's page price into the form
therefore made our lot more expensive by the fee (12-15 % depending on the
category). FunPay's own calculator (/lots/calc) gives the buyer price for any
seller price, which lets us pick the seller price that matches a target.
"""

import re
import time
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

from app.core.errors import ServiceError
from app.integrations.funpay.client import FunPayClient

CENT = Decimal("0.01")
PROBE_PRICE = Decimal("100")
FACTOR_CACHE_SECONDS = 3600

# node_id -> (buyer/seller factor, time)
_factors: dict[int, tuple[Decimal, float]] = {}


def reset_cache() -> None:
    _factors.clear()


def _amount(text) -> Decimal | None:
    cleaned = re.sub(r"[\s  ]", "", str(text or "")).replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    return value if value > 0 else None


def buyer_price(client: FunPayClient, node_id: int, seller_price: Decimal, currency: str | None) -> Decimal:
    """What buyers pay (in the account currency) for `seller_price`."""
    methods = client.calc_buyer_prices(node_id, seller_price)
    wanted = (currency or "").strip()
    prices = [
        _amount(item.get("price")) for item in methods
        if not wanted or str(item.get("unit", "")).strip() == wanted
    ]
    prices = [price for price in prices if price is not None]
    if not prices:
        raise ServiceError(
            f"FunPay не повернув ціну для покупця у валюті {wanted or 'акаунта'}.", 502
        )
    # Card payment in the account currency is what category pages show.
    return min(prices)


def _factor(client: FunPayClient, node_id: int, currency: str | None) -> Decimal:
    cached = _factors.get(node_id)
    if cached and time.time() - cached[1] < FACTOR_CACHE_SECONDS:
        return cached[0]
    factor = buyer_price(client, node_id, PROBE_PRICE, currency) / PROBE_PRICE
    if factor < 1 or factor > 2:
        raise ServiceError(f"Неочікувана комісія FunPay у категорії ({factor:.3f}).", 502)
    _factors[node_id] = (factor, time.time())
    return factor


def seller_price_for(
    client: FunPayClient,
    node_id: int,
    target_buyer_price: Decimal,
    currency: str | None,
) -> Decimal:
    """The highest seller price whose buyer price does not exceed the target."""
    if target_buyer_price is None or target_buyer_price <= 0:
        raise ServiceError("Немає коректної ціни для розрахунку.", 422)
    factor = _factor(client, node_id, currency)
    # Category pages show the price rounded half-up (4.365 -> 4.37).
    target = Decimal(target_buyer_price).quantize(CENT, rounding=ROUND_HALF_UP)
    price = (Decimal(target_buyer_price) / factor).quantize(CENT, rounding=ROUND_DOWN)
    # FunPay rounds the buyer price itself: step down a cent while we overshoot,
    # or take one cent more if that still does not exceed the target.
    for _ in range(3):
        if price < CENT:
            raise ServiceError("Ціна після комісії FunPay виходить меншою за 0.01.", 422)
        if buyer_price(client, node_id, price, currency) <= target:
            higher = price + CENT
            if buyer_price(client, node_id, higher, currency) <= target:
                return higher
            return price
        price -= CENT
    return price
