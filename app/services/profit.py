from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    """Округлює грошове значення до двох знаків після коми."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class ProfitResult:
    purchase_cost: Decimal
    sale_price: Decimal
    commission: Decimal
    net_profit: Decimal
    profitability_percent: Decimal


def calculate_profit(
    purchase_cost: Decimal,
    sale_price: Decimal,
    commission_percent: Decimal = Decimal("0"),
) -> ProfitResult:
    """Розраховує прибуток з урахуванням комісії платформи."""

    if purchase_cost < 0:
        raise ValueError("Собівартість не може бути від'ємною.")

    if sale_price < 0:
        raise ValueError("Ціна продажу не може бути від'ємною.")

    if not Decimal("0") <= commission_percent <= Decimal("100"):
        raise ValueError("Комісія має бути від 0 до 100 відсотків.")

    commission = money(sale_price * commission_percent / Decimal("100"))
    net_profit = money(sale_price - commission - purchase_cost)

    if purchase_cost == 0:
        profitability_percent = Decimal("0.00")
    else:
        profitability_percent = (
            net_profit / purchase_cost * Decimal("100")
        ).quantize(CENT, rounding=ROUND_HALF_UP)

    return ProfitResult(
        purchase_cost=money(purchase_cost),
        sale_price=money(sale_price),
        commission=commission,
        net_profit=net_profit,
        profitability_percent=profitability_percent,
    )
