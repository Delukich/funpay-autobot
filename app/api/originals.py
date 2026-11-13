"""«Знайти оригінал»: which competitor offer a sold bot copy came from."""

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import funpay_client
from app.db.models import FunPayCategory
from app.db.session import get_db
from app.services.app_settings import funpay_currency
from app.services.funpay_categories import get_subcategory_with_game
from app.services.funpay_publisher import funpay_errors
from app.services.market import cached_page_and_form
from app.services.originals import find_originals

router = APIRouter(prefix="/api/originals", tags=["originals"])


def offer_url(offer_id: int) -> str:
    return f"https://funpay.com/lots/offer?id={offer_id}"


class OriginalMatchRead(BaseModel):
    match: str
    score: float
    draft_id: int
    title: str
    title_en: str | None
    category_id: int | None
    category: str | None
    our_price: Decimal | None
    currency: str | None
    our_offer_id: int | None
    our_url: str | None
    our_state: str | None
    original_offer_id: int
    original_url: str


class OriginalSearchRead(BaseModel):
    query: str
    matches: list[OriginalMatchRead]


class OriginalDetailRead(BaseModel):
    offer_id: int
    url: str
    available: bool
    seller: str | None
    seller_id: str | None
    seller_url: str | None
    title: str | None
    price: Decimal | None
    amount: str | None
    currency: str | None
    auto_delivery: bool
    params: dict[str, str]
    short_description: str
    description: str
    images: list[str] = []


@router.get("/search", response_model=OriginalSearchRead)
def search(q: str = Query(min_length=1, max_length=500), db: Session = Depends(get_db)):
    """Match a lot title (as FunPay shows it, emojis included) to bot copies."""
    currency = funpay_currency(db)
    matches = []
    for item in find_originals(db, q):
        draft, publication = item.draft, item.publication
        category = None
        if draft.funpay_subcategory_id is not None:
            found = get_subcategory_with_game(db, draft.funpay_subcategory_id)
            if found is not None:
                category = f"{found.game.name} → {found.subcategory.name}"
        our_offer_id = publication.funpay_offer_id if publication else None
        matches.append(OriginalMatchRead(
            match=item.match,
            score=item.score,
            draft_id=draft.id,
            title=draft.title,
            title_en=draft.title_en,
            category_id=draft.funpay_subcategory_id,
            category=category,
            our_price=draft.price,
            currency=currency,
            our_offer_id=our_offer_id,
            our_url=offer_url(our_offer_id) if our_offer_id else None,
            our_state=(publication.offer_state or publication.status) if publication else None,
            original_offer_id=draft.source_offer_id,
            original_url=offer_url(draft.source_offer_id),
        ))
    return OriginalSearchRead(query=q, matches=matches)


@router.get("/{offer_id}", response_model=OriginalDetailRead)
def original_details(
    offer_id: int,
    category_id: int | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
):
    """Live data of the original offer: seller, description and, if it is still
    listed in the category, its current price and stock (reads FunPay)."""
    if offer_id <= 0:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Некоректний ID лота.")
    market_offer = None
    with funpay_client() as client, funpay_errors():
        detail = client.get_offer_detail(offer_id)
        category = db.get(FunPayCategory, category_id) if category_id else None
        if category is not None:
            page, _form = cached_page_and_form(client, category.id, category.funpay_id)
            market_offer = next((o for o in page.offers if o.offer_id == offer_id), None)
    if detail.offer_id is not None and detail.offer_id != offer_id:
        # FunPay redirects deleted offers to another page.
        detail = None
    seller_id = (detail.seller_id if detail else None) or (market_offer.seller_id if market_offer else None)
    return OriginalDetailRead(
        offer_id=offer_id,
        url=offer_url(offer_id),
        available=detail is not None or market_offer is not None,
        seller=(detail.seller if detail else None) or (market_offer.seller if market_offer else None),
        seller_id=seller_id,
        seller_url=f"https://funpay.com/users/{seller_id}/" if seller_id else None,
        title=market_offer.title if market_offer else None,
        price=market_offer.price if market_offer else None,
        amount=market_offer.amount if market_offer else None,
        currency=(market_offer.currency if market_offer else None) or funpay_currency(db),
        auto_delivery=bool(detail.auto_delivery) if detail else bool(market_offer and market_offer.auto_delivery),
        params=dict(detail.params) if detail else {},
        short_description=detail.short_description if detail else "",
        description=detail.description if detail else "",
        images=list(getattr(detail, "images", None) or []) if detail else [],
    )
