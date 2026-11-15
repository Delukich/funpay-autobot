from decimal import ROUND_HALF_UP, Decimal

import pytest

from app.core.errors import ServiceError
from app.services import pricing


@pytest.fixture(autouse=True)
def clean_cache():
    pricing.reset_cache()
    yield
    pricing.reset_cache()


class Calc:
    """FunPay-like calculator: buyer = seller * fee, rounded to cents, several methods."""

    def __init__(self, fee="1.14894"):
        self.fee = Decimal(fee)
        self.calls = []

    def calc_buyer_prices(self, node_id, price):
        self.calls.append(Decimal(str(price)))
        euro = (Decimal(str(price)) * self.fee).quantize(Decimal("0.01"), ROUND_HALF_UP)
        return [
            {"name": "Card RU", "price": "10 834.41", "unit": "₽", "pos": 25},
            {"name": "Card RU", "price": str(euro * Decimal("1.1")), "unit": "$", "pos": 26},
            {"name": "Card RU", "price": str(euro), "unit": "€", "pos": 27},
        ]


def test_buyer_price_picks_account_currency():
    assert pricing.buyer_price(Calc(), 970, Decimal("4.35"), "€") == Decimal("5.00")
    with pytest.raises(ServiceError, match="валюті"):
        pricing.buyer_price(Calc(), 970, Decimal("4.35"), "zł")


def test_seller_price_makes_buyer_price_match_competitor():
    calc = Calc()
    # Competitor is shown to buyers at 4.365 (≈4.37); our lot must not be dearer.
    price = pricing.seller_price_for(calc, 970, Decimal("4.365"), "€")
    assert price == Decimal("3.80")
    assert pricing.buyer_price(calc, 970, price, "€") <= Decimal("4.37")
    # One step higher would already cost buyers more than the competitor.
    assert pricing.buyer_price(calc, 970, price + Decimal("0.01"), "€") > Decimal("4.37")


def test_factor_is_cached_per_category():
    calc = Calc()
    pricing.seller_price_for(calc, 970, Decimal("10"), "€")
    pricing.seller_price_for(calc, 970, Decimal("20"), "€")
    assert calc.calls.count(Decimal("100")) == 1


def test_steps_down_when_rounding_overshoots():
    class Overshoot(Calc):
        def calc_buyer_prices(self, node_id, price):
            result = super().calc_buyer_prices(node_id, price)
            if Decimal(str(price)) != Decimal("100") and Decimal(str(price)) >= Decimal("8.70"):
                result[-1]["price"] = "10.01"  # rounds above the target
            return result

    assert pricing.seller_price_for(Overshoot(), 970, Decimal("10"), "€") == Decimal("8.69")


def test_invalid_inputs():
    with pytest.raises(ServiceError):
        pricing.seller_price_for(Calc(), 970, Decimal("0"), "€")
    with pytest.raises(ServiceError, match="комісія"):
        pricing.seller_price_for(Calc(fee="3"), 970, Decimal("5"), "€")
    assert pricing._amount("10 834.41") == Decimal("10834.41")
    assert pricing._amount("5") == Decimal("5")
    assert pricing._amount("—") is None


def test_placeholder_currency_never_replaces_the_account_currency(api_session_factory):
    from app.db.models import AppSettings
    from app.services.app_settings import funpay_currency, remember_funpay_currency

    with api_session_factory() as db:
        remember_funpay_currency(db, "₽")
        remember_funpay_currency(db, "¤")  # FunPay's "no session" placeholder
        assert funpay_currency(db) == "₽"

        db.get(AppSettings, 1).funpay_currency = "¤"  # saved by an older version
        db.commit()
        assert funpay_currency(db) is None
