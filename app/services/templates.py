"""Listing templates: titles and descriptions with placeholders."""

from string import Formatter

from sqlalchemy.orm import Session

from app.db.models import ListingTemplate, Product
from app.services.drafts import TITLE_MAX_LENGTH
from app.services.funpay_categories import get_subcategory_with_game


PLACEHOLDERS = {
    "name": "назва товару",
    "description": "опис товару",
    "price": "ціна продажу товару",
    "currency": "валюта товару",
    "game": "гра категорії FunPay",
    "region": "регіон гри (може бути порожнім)",
    "category": "підкатегорія FunPay",
}


def placeholders_in(text: str) -> set[str]:
    try:
        return {
            name
            for _, name, _, _ in Formatter().parse(text)
            if name is not None
        }
    except ValueError:
        raise ValueError(
            "Неправильні фігурні дужки. Підстановка пишеться як {name}, "
            "а сама дужка — як {{ або }}."
        ) from None


def validate_template_text(text: str | None) -> None:
    if not text:
        return

    names = placeholders_in(text)
    unknown = sorted(name for name in names if name not in PLACEHOLDERS)
    if unknown or "" in names:
        shown = ", ".join("{" + name + "}" for name in unknown) or "{}"
        available = ", ".join("{" + name + "}" for name in PLACEHOLDERS)
        raise ValueError(f"Невідомі підстановки: {shown}. Доступні: {available}.")


def template_context(
    db: Session,
    product: Product,
    category_id: int | None = None,
) -> dict[str, str]:
    item = get_subcategory_with_game(db, category_id or product.funpay_subcategory_id or 0)

    return {
        "name": product.name,
        "description": product.description or "",
        "price": "" if product.sale_price is None else format(product.sale_price, "f"),
        "currency": product.currency or "",
        "game": item.game.name if item else "",
        "region": (item.game.region or "") if item else "",
        "category": item.subcategory.name if item else "",
    }


def _render(text: str | None, context: dict[str, str]) -> str | None:
    if not text:
        return None
    # Collapse doubled spaces left by empty placeholders such as {region}.
    lines = (" ".join(line.split()) for line in text.format_map(context).splitlines())
    return "\n".join(lines).strip() or None


def render_template(
    db: Session,
    template: ListingTemplate,
    product: Product,
    category_id: int | None = None,
) -> dict[str, str | None]:
    context = template_context(db, product, category_id)
    title = _render(template.title, context)

    return {
        "title": title[:TITLE_MAX_LENGTH] if title else None,
        "description": _render(template.description, context),
        "title_en": (_render(template.title_en, context) or "")[:TITLE_MAX_LENGTH] or None,
        "description_en": _render(template.description_en, context),
    }
