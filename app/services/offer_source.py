from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.errors import ServiceError
from app.integrations.funpay.client import FunPayClient
from app.integrations.funpay.market import MarketOffer, parse_category_page
from app.integrations.funpay.offer_detail import OfferDetail
from app.services.funpay_categories import require_active_subcategory
from app.db.models.category import CATEGORY_KIND_LOTS
from app.integrations.funpay.offers import OfferForm, OwnOffer


@dataclass
class SourceOffer:
    category_id: int
    node_id: int
    game: str
    category: str
    market: MarketOffer
    detail: OfferDetail


def load_source_offer(
    db: Session,
    client: FunPayClient,
    category_id: int,
    offer_id: int,
    page=None,
) -> SourceOffer:
    """Load a complete source offer from a FunPay category.

    `page` is an already parsed category page to reuse (fewer FunPay requests);
    when the offer is not on it, a fresh page is loaded.
    """

    if isinstance(offer_id, bool) or not isinstance(offer_id, int) or offer_id <= 0:
        raise ServiceError("Некоректний ID оголошення.", 422)

    try:
        item = require_active_subcategory(db, category_id)
    except ValueError as exc:
        raise ServiceError(str(exc), 404) from exc

    node_id = item.subcategory.funpay_id
    market_offer = None
    if page is not None:
        market_offer = next((o for o in page.offers if o.offer_id == offer_id), None)
    if market_offer is None:
        page = parse_category_page(client.get_category_page(node_id))
        market_offer = next(
            (offer for offer in page.offers if offer.offer_id == offer_id),
            None,
        )

    if market_offer is None:
        raise ServiceError(
            "Оголошення не знайдено в обраній категорії. Онови каталог і спробуй ще раз.",
            404,
        )

    detail = client.get_offer_detail(offer_id)

    if detail.offer_id is not None and detail.offer_id != offer_id:
        raise ServiceError(
            "FunPay повернув сторінку іншого оголошення.",
            502,
        )

    return SourceOffer(
        category_id=category_id,
        node_id=node_id,
        game=item.game.name + (
            f" ({item.game.region})" if item.game.region else ""
        ),
        category=item.subcategory.name,
        market=market_offer,
        detail=detail,
    )

@dataclass
class OwnSourceOffer:
    category_id: int
    node_id: int
    game: str
    category: str
    own_offer: OwnOffer
    form: OfferForm


def load_own_offer(
    db: Session,
    client: FunPayClient,
    category_id: int,
    offer_id: int,
) -> OwnSourceOffer:
    """Load a complete form of a seller-owned FunPay offer."""

    if isinstance(offer_id, bool) or not isinstance(offer_id, int) or offer_id <= 0:
        raise ServiceError("Некоректний ID оголошення.", 422)

    try:
        item = require_active_subcategory(db, category_id)
    except ValueError as exc:
        raise ServiceError(str(exc), 404) from exc

    if item.subcategory.kind != CATEGORY_KIND_LOTS:
        raise ServiceError(
            "Переписування доступне лише для категорій із лотами.",
            422,
        )

    node_id = item.subcategory.funpay_id

    own_offers = client.get_own_offers(node_id)
    own_offer = next(
        (offer for offer in own_offers if offer.offer_id == offer_id),
        None,
    )

    if own_offer is None:
        raise ServiceError(
            "Цей лот не знайдено серед твоїх оголошень у вибраній категорії.",
            404,
        )

    form = client.get_offer_form(node_id, offer_id)

    if form.hidden.get("offer_id") != str(offer_id):
        raise ServiceError(
            "FunPay повернув форму іншого оголошення.",
            502,
        )

    return OwnSourceOffer(
        category_id=category_id,
        node_id=node_id,
        game=item.game.name + (
            f" ({item.game.region})" if item.game.region else ""
        ),
        category=item.subcategory.name,
        own_offer=own_offer,
        form=form,
    )