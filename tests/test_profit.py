from decimal import Decimal

import pytest

from app.services.profit import calculate_profit


def test_calculates_profit_with_commission():
    result = calculate_profit(
        purchase_cost=Decimal("10"),
        sale_price=Decimal("15"),
        commission_percent=Decimal("5"),
    )

    assert result.commission == Decimal("0.75")
    assert result.net_profit == Decimal("4.25")
    assert result.profitability_percent == Decimal("42.50")


def test_calculates_loss():
    result = calculate_profit(
        purchase_cost=Decimal("20"),
        sale_price=Decimal("15"),
        commission_percent=Decimal("5"),
    )

    assert result.net_profit == Decimal("-5.75")


def test_zero_purchase_cost():
    result = calculate_profit(
        purchase_cost=Decimal("0"),
        sale_price=Decimal("15"),
        commission_percent=Decimal("5"),
    )

    assert result.net_profit == Decimal("14.25")
    assert result.profitability_percent == Decimal("0.00")


@pytest.mark.parametrize(
    ("cost", "price", "commission"),
    [
        (Decimal("-1"), Decimal("10"), Decimal("5")),
        (Decimal("10"), Decimal("-1"), Decimal("5")),
        (Decimal("10"), Decimal("15"), Decimal("101")),
        (Decimal("10"), Decimal("15"), Decimal("-1")),
    ],
)
def test_rejects_invalid_values(cost, price, commission):
    with pytest.raises(ValueError):
        calculate_profit(cost, price, commission)
