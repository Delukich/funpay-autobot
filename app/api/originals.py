"""«Знайти оригінал»: which competitor offer a sold bot copy came from."""

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import funpay_client
from app.db.session import get_db
from app.services.funpay_categories import get_subcategory_with_game
from app.services.app_settings import funpay_currency
from app.services.originals import find_originals
from app.services.original_details import get_original_details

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
    images: list[str] = Field(default_factory=list)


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
    """Return live details of the original FunPay offer."""
    if offer_id <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="??????????? ID ????.",
        )

    with funpay_client() as client:
        result = get_original_details(
            db=db,
            client=client,
            offer_id=offer_id,
            category_id=category_id,
        )

    return OriginalDetailRead(**result)
