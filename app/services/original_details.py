from sqlalchemy.orm import Session

from app.db.models import FunPayCategory
from app.integrations.funpay.client import FunPayClient
from app.services.app_settings import funpay_currency
from app.services.funpay_publisher import funpay_errors
from app.services.market import cached_page_and_form


def offer_url(offer_id: int) -> str:
    return f"https://funpay.com/lots/offer?id={offer_id}"


def get_original_details(
    db: Session,
    client: FunPayClient,
    offer_id: int,
    category_id: int | None = None,
) -> dict:
    """Fetch live details of a competitor's original FunPay offer."""

    if offer_id <= 0:
        raise ValueError("Некоректний ID лота.")

    market_offer = None

    with funpay_errors():
        detail = client.get_offer_detail(offer_id)

        category = db.get(FunPayCategory, category_id) if category_id else None
        if category is not None:
            page, _form = cached_page_and_form(
                client,
                category.id,
                category.funpay_id,
                require_form=False,  # works in a category at its limit too
            )
            market_offer = next(
                (offer for offer in page.offers if offer.offer_id == offer_id),
                None,
            )

    if detail.offer_id is not None and detail.offer_id != offer_id:
        detail = None
        market_offer = None
        market_offer = None

    seller_id = (
        (detail.seller_id if detail else None)
        or (market_offer.seller_id if market_offer else None)
    )

    return {
        "offer_id": offer_id,
        "url": offer_url(offer_id),
        "available": detail is not None or market_offer is not None,
        "seller": (
            (detail.seller if detail else None)
            or (market_offer.seller if market_offer else None)
        ),
        "seller_id": seller_id,
        "seller_url": (
            f"https://funpay.com/users/{seller_id}/" if seller_id else None
        ),
        "title": market_offer.title if market_offer else None,
        "price": market_offer.price if market_offer else None,
        "amount": market_offer.amount if market_offer else None,
        "currency": (
            (market_offer.currency if market_offer else None)
            or funpay_currency(db)
        ),
        "auto_delivery": (
            bool(detail.auto_delivery)
            if detail
            else bool(market_offer and market_offer.auto_delivery)
        ),
        "params": dict(detail.params) if detail else {},
        "short_description": detail.short_description if detail else "",
        "description": detail.description if detail else "",
        "images": list(getattr(detail, "images", None) or []) if detail else [],
    }
