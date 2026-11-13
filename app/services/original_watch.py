"""Watch the competitor offers that bot copies were made from.

A copy only makes sense while its original exists. This module checks each
original and, depending on the mode chosen in Settings:

* off      - nothing happens;
* notify   - a Telegram message when an original disappears;
* replace  - a new copy from the same category is published (with the usual
             random pauses and limits) and the old copy is deleted.

Safeguards (deleting live offers is not reversible):
* "gone" means FunPay answered 404 "offer not found" - FunPay errors, 429 and
  timeouts never count. It is confirmed by GONE_CONFIRMATIONS checks that are
  at least RECHECK_AFTER_GONE apart.
* If a large share of one batch looks gone, FunPay (not the sellers) is the
  likely cause: nothing is marked or deleted.
* "replace" first publishes a new copy from the same category (its auto-copy
  criteria if it is in the queue, else the market filter) and only then
  deletes the old copy, so a failed copy never costs a lot. The new offer is
  recorded before the deletion: a retry only repeats the deletion.
"""

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import AppSettings, AutoCopyCategory, ListingDraft, Publication
from app.db.models.publication import OFFER_STATE_ACTIVE, OFFER_STATE_INACTIVE
from app.integrations.funpay.client import FunPayClient
from app.core.errors import ServiceError
from app.services import auto_copy, competitor_copy, funpay_session, publish_pacing
from app.services.funpay_offers import delete_offer
from app.services.funpay_publisher import PublishError, funpay_errors
from app.services.market import MarketError, copy_candidates

logger = logging.getLogger(__name__)

MODES = ("off", "notify", "replace")
GONE_CONFIRMATIONS = 2
RECHECK_AFTER_GONE = timedelta(minutes=10)
UNKNOWN_RETRY = timedelta(minutes=10)
MAX_PER_PASS = 10
MAX_REPLACEMENTS_PER_PASS = 2
PAUSE_BETWEEN_CHECKS = 3.0
MASS_GONE_MIN = 4
MASS_GONE_SHARE = 0.5

ALIVE, SUSPECT, GONE = "alive", "suspect", "gone"
_NOT_FOUND_MARKERS = (
    "пропозицію не знайдено",   # uk
    "предложение не найдено",   # ru
    "offer not found",          # en
)

Notify = Callable[[str], None]
_pass_lock = threading.Lock()


class RateLimited(Exception):
    """FunPay answered 429: stop checking for a while."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def classify(client: FunPayClient, offer_id: int) -> str:
    """"alive", "gone" or "unknown" (could not tell: never treated as gone)."""
    try:
        status, body = client.probe_offer(offer_id)
    except Exception as exc:  # network errors, timeouts
        logger.info("Original %s check failed: %s", offer_id, type(exc).__name__)
        return "unknown"
    if status == 429:
        raise RateLimited()
    if status == 200:
        return ALIVE
    if status == 404:
        head = body[:3000].casefold()
        if any(marker in head for marker in _NOT_FOUND_MARKERS):
            return GONE
    return "unknown"


def check_interval() -> timedelta:
    return timedelta(minutes=max(5, settings.ORIGINAL_CHECK_INTERVAL_MINUTES))


def get_mode(db: Session) -> str:
    app = db.get(AppSettings, 1)
    mode = app.original_watch_mode if app else "off"
    return mode if mode in MODES else "off"


def watched(db: Session):
    """Live copies of competitor offers (not replaced, not deleted)."""
    return (
        select(Publication, ListingDraft)
        .join(ListingDraft, ListingDraft.id == Publication.draft_id)
        .where(
            Publication.status == "published",
            Publication.funpay_offer_id.is_not(None),
            Publication.funpay_node_id.is_not(None),
            Publication.replaced_at.is_(None),
            or_(
                Publication.offer_state.is_(None),
                Publication.offer_state.in_((OFFER_STATE_ACTIVE, OFFER_STATE_INACTIVE)),
            ),
            ListingDraft.source_offer_id.is_not(None),
            ListingDraft.source_kind.is_distinct_from("own"),
        )
    )


def due_items(db: Session, limit: int = MAX_PER_PASS) -> list[tuple[Publication, ListingDraft]]:
    now = _now()
    rows = db.execute(
        watched(db)
        .where(or_(Publication.original_next_check_at.is_(None), Publication.original_next_check_at <= now))
        .order_by(Publication.original_next_check_at.asc().nulls_first(), Publication.id)
        .limit(limit)
    ).all()
    return [(publication, draft) for publication, draft in rows]


@dataclass
class WatchResult:
    checked: int = 0
    alive: int = 0
    suspect: int = 0
    gone: int = 0
    replaced: int = 0
    unknown: int = 0
    rate_limited: bool = False
    anomaly: bool = False
    notes: list[str] = field(default_factory=list)


def _short(text: str, limit: int = 70) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _label(publication: Publication, draft: ListingDraft) -> str:
    return f"лот #{publication.funpay_offer_id} «{_short(draft.title)}»"


REPLACEMENT_CANDIDATES = 3
# Competitor offers that could not be copied as a replacement (this process only).
_replacement_skips: dict[int, set[int]] = {}


def _replacement_candidates(db: Session, client: FunPayClient, category_id: int):
    """Competitor offers that may replace a copy in this category, best first.

    The category's auto-copy criteria are used when it is in the auto-copy
    queue; otherwise the market page's default filter.
    """
    from app.api.market import OfferFilterRead  # parses the saved filter JSON

    app = db.get(AppSettings, 1)
    entry = db.scalar(select(AutoCopyCategory).where(AutoCopyCategory.category_id == category_id))
    if entry is not None:
        filters, sort = auto_copy.entry_filter(entry, app), auto_copy.entry_sort(entry)
        skipped = set(entry.skipped_offer_ids or [])
    else:
        filters = OfferFilterRead(**((app.market_filters if app else None) or {})).to_filter()
        sort, skipped = "strongest", set()
    with funpay_errors():
        candidates = copy_candidates(db, client, category_id, filters, sort=sort)
    excluded = auto_copy.already_copied(db, category_id) | skipped | _replacement_skips.get(category_id, set())
    own = auto_copy.own_seller_id(client)
    return [
        offer for offer in candidates
        if offer.offer_id not in excluded and not (own and offer.seller_id == own)
    ]


def _publish_replacement(
    db: Session, client: FunPayClient, publication: Publication, draft: ListingDraft
) -> str | None:
    """Copy a new competitor offer into the same category. Returns why not, or None."""
    category_id = draft.funpay_subcategory_id
    try:
        pool = _replacement_candidates(db, client, category_id)
    except MarketError:
        pool = []
    except PublishError as exc:
        return f"не вдалося знайти заміну: {exc.message}"
    if not pool:
        return "у категорії немає нових лотів конкурентів для заміни"

    for offer in pool[:REPLACEMENT_CANDIDATES]:
        try:
            with funpay_errors():
                result = competitor_copy.copy_and_publish_source_offer(db, client, category_id, offer.offer_id)
        except competitor_copy.AIGenerationError as exc:
            db.rollback()
            return f"AI недоступний, заміну відкладено: {exc.message}"
        except ServiceError as exc:
            db.rollback()
            if exc.status_code in (404, 422):
                # This competitor offer does not fit: try the next one.
                _replacement_skips.setdefault(category_id, set()).add(offer.offer_id)
                continue
            if exc.status_code in (409, 429):
                return f"заміну відкладено: {exc.message}"
            return f"не вдалося опублікувати заміну: {exc.message}"
        publication.replaced_by_offer_id = result.get("offer_id")
        db.commit()
        return None
    return "найближчі лоти конкурентів не підійшли для копіювання, спробую пізніше"


def _try_replace(
    db: Session,
    client: FunPayClient,
    publication: Publication,
    draft: ListingDraft,
    notify: Notify | None,
) -> str | None:
    """Publish a new copy from the same category, then delete the old one.

    The new offer comes first, so a failed copy never leaves the category with
    one lot less. Returns why it did not finish, or None when done.
    """
    if not funpay_session.ensure(client, notify):
        return "сесія FunPay недійсна — онови FUNPAY_GOLDEN_KEY"

    if publication.replaced_by_offer_id is None:
        reason = _publish_replacement(db, client, publication, draft)
        if reason:
            return reason

    with publish_pacing.try_exclusive_publish() as acquired:
        if not acquired:
            return (f"новий лот #{publication.replaced_by_offer_id} опубліковано; "
                    "старий видалю наступного разу (зараз іде публікація)")
        try:
            delete_offer(client, publication.funpay_node_id, publication.funpay_offer_id)
        except PublishError as exc:
            return (f"новий лот #{publication.replaced_by_offer_id} опубліковано, "
                    f"але FunPay не видалив старий: {exc.message}")

    now = _now()
    publication.offer_state = "deleted"
    publication.offer_checked_at = now
    publication.replaced_at = now
    db.commit()
    logger.info("Replaced copy %s by %s: original %s is gone.",
                publication.funpay_offer_id, publication.replaced_by_offer_id, draft.source_offer_id)
    if notify:
        notify(
            f"🔄 Замінено: оригінал конкурента #{draft.source_offer_id} зник, тож твій лот "
            f"#{publication.funpay_offer_id} видалено, а замість нього опубліковано #{publication.replaced_by_offer_id}."
        )
    return None


def run_pass(
    db: Session,
    client: FunPayClient,
    notify: Notify | None = None,
    *,
    limit: int = MAX_PER_PASS,
    sleep: Callable[[float], None] = time.sleep,
) -> WatchResult:
    """One pass over the originals that are due. Only one pass runs at a time."""
    if not _pass_lock.acquire(blocking=False):
        busy = WatchResult()
        busy.notes.append("перевірка вже виконується")
        return busy
    try:
        return _run_pass(db, client, notify, limit=limit, sleep=sleep)
    finally:
        _pass_lock.release()


def _run_pass(
    db: Session,
    client: FunPayClient,
    notify: Notify | None,
    *,
    limit: int,
    sleep: Callable[[float], None],
) -> WatchResult:
    result = WatchResult()
    mode = get_mode(db)
    if mode == "off":
        result.notes.append("режим вимкнено")
        return result

    items = due_items(db, limit)
    outcomes: list[tuple[Publication, ListingDraft, str]] = []
    for index, (publication, draft) in enumerate(items):
        if index:
            sleep(PAUSE_BETWEEN_CHECKS)
        try:
            outcomes.append((publication, draft, classify(client, draft.source_offer_id)))
        except RateLimited:
            result.rate_limited = True
            result.notes.append("FunPay відповів 429 — перевірку призупинено")
            break
    result.checked = len(outcomes)

    # A batch where most originals "vanish" at once points at FunPay itself.
    gone_now = sum(1 for _, _, state in outcomes if state == GONE)
    if gone_now >= MASS_GONE_MIN and gone_now / len(outcomes) >= MASS_GONE_SHARE:
        result.anomaly = True
        result.notes.append(
            f"{gone_now} з {len(outcomes)} оригіналів «зникли» одночасно — схоже на збій FunPay, нічого не змінено"
        )
        if notify:
            notify(
                f"⚠️ Контроль оригіналів: {gone_now} з {len(outcomes)} оригіналів зникли одночасно. "
                "Схоже на збій FunPay — лоти не чіпаю, перевірю пізніше."
            )
        now = _now()
        for publication, _draft, _state in outcomes:
            publication.original_next_check_at = now + UNKNOWN_RETRY
        db.commit()
        result.unknown = len(outcomes)
        return result

    for publication, draft, state in outcomes:
        now = _now()
        publication.original_checked_at = now
        if state == ALIVE:
            result.alive += 1
            publication.original_state = ALIVE
            publication.original_gone_checks = 0
            publication.original_next_check_at = now + check_interval()
        elif state == "unknown":
            result.unknown += 1
            publication.original_next_check_at = now + UNKNOWN_RETRY
        else:  # GONE
            publication.original_gone_checks += 1
            if publication.original_gone_checks < GONE_CONFIRMATIONS:
                result.suspect += 1
                publication.original_state = SUSPECT
                publication.original_next_check_at = now + RECHECK_AFTER_GONE
            else:
                result.gone += 1
                first_time = publication.original_state != GONE
                publication.original_state = GONE
                publication.original_next_check_at = now + check_interval()
                db.commit()
                if first_time and notify:
                    notify(
                        f"⚠️ Оригінал #{draft.source_offer_id} зник з FunPay: твій {_label(publication, draft)} "
                        + ("буде замінено." if mode == "replace" else "потребує уваги.")
                    )
                if mode == "replace" and result.replaced < MAX_REPLACEMENTS_PER_PASS:
                    reason = _try_replace(db, client, publication, draft, notify)
                    if reason is None:
                        result.replaced += 1
                    else:
                        result.notes.append(f"{_label(publication, draft)}: не замінено — {reason}")
                        if first_time and notify:
                            notify(f"ℹ️ {_label(publication, draft)} не замінено: {reason}.")
                        publication.original_next_check_at = now + UNKNOWN_RETRY
        db.commit()
    return result


def counts(db: Session) -> dict[str, int]:
    """Numbers for the Settings panel."""
    rows = db.execute(watched(db)).all()
    states = [publication.original_state for publication, _ in rows]
    replaced = len(db.scalars(select(Publication.id).where(Publication.replaced_at.is_not(None))).all())
    return {
        "watched": len(rows),
        "alive": states.count(ALIVE),
        "suspect": states.count(SUSPECT),
        "gone": states.count(GONE),
        "unchecked": states.count(None),
        "replaced": replaced,
    }
