"""Settings and status of the watch over the originals of copied lots."""

from dataclasses import asdict
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import funpay_client
from app.api.settings import get_or_create_settings
from app.core.config import settings
from app.db.models import ListingDraft, Publication
from app.db.session import get_db
from app.services import original_watch
from app.services.notifications import notify

router = APIRouter(prefix="/api/original-watch", tags=["original-watch"])

Mode = Literal["off", "notify", "replace"]


class WatchedItem(BaseModel):
    publication_id: int
    title: str
    our_offer_id: int | None
    our_url: str | None
    original_offer_id: int
    original_url: str
    state: str | None
    checked_at: datetime | None
    replaced_at: datetime | None
    replaced_by_offer_id: int | None = None


class WatchStatus(BaseModel):
    mode: Mode
    auto_copy_enabled: bool
    funpay_configured: bool
    interval_minutes: int
    counts: dict[str, int]
    gone: list[WatchedItem]
    replaced: list[WatchedItem]


class ModeUpdate(BaseModel):
    mode: Mode


class RunResult(BaseModel):
    checked: int
    alive: int
    suspect: int
    gone: int
    replaced: int
    unknown: int
    rate_limited: bool
    anomaly: bool
    notes: list[str]


def _item(publication: Publication, draft: ListingDraft) -> WatchedItem:
    return WatchedItem(
        publication_id=publication.id,
        title=draft.title,
        our_offer_id=publication.funpay_offer_id,
        our_url=f"https://funpay.com/lots/offer?id={publication.funpay_offer_id}"
        if publication.funpay_offer_id else None,
        original_offer_id=draft.source_offer_id,
        original_url=f"https://funpay.com/lots/offer?id={draft.source_offer_id}",
        state=publication.original_state,
        checked_at=publication.original_checked_at,
        replaced_at=publication.replaced_at,
        replaced_by_offer_id=publication.replaced_by_offer_id,
    )


def build_status(db: Session) -> WatchStatus:
    app_settings = get_or_create_settings(db)
    live = original_watch.watched(db).where(Publication.original_state == original_watch.GONE)
    gone = [_item(p, d) for p, d in db.execute(live.order_by(Publication.id.desc())).all()]
    replaced_rows = db.execute(
        select(Publication, ListingDraft)
        .join(ListingDraft, ListingDraft.id == Publication.draft_id)
        .where(Publication.replaced_at.is_not(None))
        .order_by(Publication.replaced_at.desc())
        .limit(10)
    ).all()
    return WatchStatus(
        mode=original_watch.get_mode(db),
        auto_copy_enabled=app_settings.auto_copy_enabled,
        funpay_configured=bool(settings.FUNPAY_GOLDEN_KEY),
        interval_minutes=max(5, settings.ORIGINAL_CHECK_INTERVAL_MINUTES),
        counts=original_watch.counts(db),
        gone=gone,
        replaced=[_item(p, d) for p, d in replaced_rows],
    )


@router.get("", response_model=WatchStatus)
def get_status(db: Session = Depends(get_db)):
    return build_status(db)


@router.put("/mode", response_model=WatchStatus)
def set_mode(data: ModeUpdate, db: Session = Depends(get_db)):
    app_settings = get_or_create_settings(db)
    app_settings.original_watch_mode = data.mode
    db.commit()
    return build_status(db)


@router.post("/run", response_model=RunResult)
def run_now(db: Session = Depends(get_db)):
    """One pass right now (at most 10 originals; replaces copies in "replace" mode)."""
    with funpay_client() as client:
        result = original_watch.run_pass(db, client, notify)
    return RunResult(**asdict(result))
