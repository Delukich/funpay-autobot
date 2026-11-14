import asyncio

from app.db.session import SessionLocal
from app.services.originals import find_originals


def _search_originals(title: str):
    db = SessionLocal()
    try:
        return find_originals(db, title)
    finally:
        db.close()


async def search_originals(title: str):
    return await asyncio.to_thread(_search_originals, title)
from app.db.models import ListingDraft
from app.core.config import settings
from app.integrations.funpay.client import FunPayClient
from app.services.original_details import get_original_details


def _get_original_details(draft_id: int):
    if not settings.FUNPAY_GOLDEN_KEY:
        raise RuntimeError("FunPay не налаштований. Перевірте FUNPAY_GOLDEN_KEY у .env.")

    db = SessionLocal()
    try:
        draft = db.get(ListingDraft, draft_id)

        if draft is None or draft.source_offer_id is None or draft.source_kind == "own":
            raise ValueError("Оригінал для цього оголошення не знайдено.")

        offer_id = draft.source_offer_id
        category_id = draft.funpay_subcategory_id

        with FunPayClient(settings.FUNPAY_GOLDEN_KEY) as client:
            return get_original_details(
                db=db,
                client=client,
                offer_id=offer_id,
                category_id=category_id,
            )
    finally:
        db.close()


async def get_original_details_for_draft(draft_id: int):
    return await asyncio.to_thread(_get_original_details, draft_id)
