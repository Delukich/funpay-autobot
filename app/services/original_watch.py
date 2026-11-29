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
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import func, or_, select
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
RECHECK_AFTER_GONE = timedelta(minutes=2)
UNKNOWN_RETRY = timedelta(minutes=10)
MAX_PER_PASS = 100
MAX_REPLACEMENTS_PER_PASS = 2
MASS_GONE_MIN = 4
MASS_GONE_SHARE = 0.5
_WATCH_LOCK_KEY = (1179791711, 1)

ALIVE, SUSPECT, GONE = "alive", "suspect", "gone"
_NOT_FOUND_MARKERS = (
    "пропозицію не знайдено",   # uk
    "предложение не найдено",   # ru
    "offer not found",          # en
)

Notify = Callable[[str], None]
_pass_lock = threading.Lock()


class _AdaptiveProbePacer:
    """Starts cautiously, ramps read traffic up, and backs off after HTTP 429."""

    def __init__(self):
        maximum = max(0.1, float(settings.ORIGINAL_WATCH_MAX_REQUESTS_PER_SECOND))
        initial = min(maximum, max(0.1, float(settings.ORIGINAL_WATCH_INITIAL_REQUESTS_PER_SECOND)))
        self._minimum_interval = 1.0 / maximum
        self._interval = 1.0 / initial
        self._maximum_interval = 10.0
        self._next_request_at = 0.0
        self._successes = 0
        self._cooldown_until = 0.0
        self._cooldown_event = threading.Event()
        self._lock = threading.Lock()

    def wait_turn(self, sleep: Callable[[float], None]) -> None:
        with self._lock:
            now = time.monotonic()
            if self._cooldown_until > now:
                raise RateLimited()
            if self._cooldown_until:
                self._cooldown_until = 0.0
                self._cooldown_event.clear()
            scheduled = max(now, self._next_request_at)
            self._next_request_at = scheduled + self._interval
            delay = scheduled - now
        if delay > 0:
            if sleep is time.sleep:
                if self._cooldown_event.wait(delay):
                    raise RateLimited()
            else:
                sleep(delay)
                with self._lock:
                    if self._cooldown_until > time.monotonic():
                        raise RateLimited()

    def record_success(self) -> None:
        with self._lock:
            self._successes += 1
            if self._successes >= 50:
                self._interval = max(self._minimum_interval, self._interval - 0.05)
                self._successes = 0

    def record_rate_limit(self) -> None:
        with self._lock:
            self._interval = min(self._maximum_interval, self._interval * 2)
            self._successes = 0
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + 15 * 60)
            self._cooldown_event.set()


_probe_pacer = _AdaptiveProbePacer()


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


def check_interval(publication_id: int | None = None) -> timedelta:
    """Configured check cadence with stable per-publication staggering."""
    interval = timedelta(minutes=max(5, settings.ORIGINAL_CHECK_INTERVAL_MINUTES))
    if publication_id is None:
        return interval
    jitter_window = interval.total_seconds() * 0.1
    # Stable jitter avoids synchronized bursts after restarts without storing
    # another timestamp or changing the overall cadence materially.
    fraction = ((publication_id * 2654435761) % 1000) / 1000
    return interval + timedelta(seconds=jitter_window * fraction)


@contextmanager
def _distributed_pass_lock(db: Session):
    """Prevent duplicate watch loops in multiple Uvicorn worker processes."""
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        yield True
        return

    connection = bind.connect()
    acquired = False
    try:
        acquired = bool(connection.execute(
            select(func.pg_try_advisory_lock(*_WATCH_LOCK_KEY))
        ).scalar_one())
        yield acquired
    finally:
        if acquired:
            try:
                unlocked = connection.execute(
                    select(func.pg_advisory_unlock(*_WATCH_LOCK_KEY))
                ).scalar_one()
                if not unlocked:
                    connection.invalidate()
            except Exception:
                # Closing an invalidated PostgreSQL connection releases its
                # session lock even when explicit unlock fails.
                connection.invalidate()
        connection.close()


def wants_notification(db: Session, kind: str) -> bool:
    """Whether the Telegram message "original_gone" / "replaced" is switched on (default: yes)."""
    app = db.get(AppSettings, 1)
    return True if app is None else bool(getattr(app, f"notify_{kind}", True))


def delete_first_enabled(db: Session) -> bool:
    """True: the old lot is deleted before the replacement is published."""
    app = db.get(AppSettings, 1)
    return bool(app and getattr(app, "replace_delete_first", False))


# The message of FunPay's page when the form of a NEW lot is not offered
# (typically: the category is at its limit of lots).
NO_FORM_MARKER = "На сторінці FunPay немає форми лота"


def pending_items(db: Session, limit: int = MAX_REPLACEMENTS_PER_PASS):
    """Copies whose old lot is deleted but whose replacement is not published yet."""
    now = _now()
    return db.execute(
        select(Publication, ListingDraft)
        .join(ListingDraft, ListingDraft.id == Publication.draft_id)
        .where(
            Publication.replacement_pending.is_(True),
            Publication.replaced_at.is_(None),
            or_(Publication.original_next_check_at.is_(None), Publication.original_next_check_at <= now),
        )
        .order_by(Publication.id)
        .limit(limit)
    ).all()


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


def due_items(db: Session, limit: int | None = None) -> list[tuple[Publication, ListingDraft]]:
    now = _now()
    limit = max(1, min(1000, int(limit or settings.ORIGINAL_WATCH_BATCH_SIZE)))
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
    anomaly_gone: int = 0
    notes: list[str] = field(default_factory=list)


def _short(text: str, limit: int = 70) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _label(publication: Publication, draft: ListingDraft) -> str:
    return f"лот #{publication.funpay_offer_id} «{_short(draft.title)}»"


REPLACEMENT_CANDIDATES = 3
# Competitor offers that could not be copied as a replacement (this process only).
_replacement_skips: dict[int, set[int]] = {}
# The last FunPay refusal per category, so later passes can still say why.
_replacement_refusals: dict[int, str] = {}


def _replacement_candidates(db: Session, client: FunPayClient, category_id: int):
    """Competitor offers that may replace a copy in this category, best first.

    The category's auto-copy criteria are used when it is in the auto-copy
    queue; otherwise the common auto-copy criteria and order.
    """
    app = db.get(AppSettings, 1)
    entry = db.scalar(select(AutoCopyCategory).where(AutoCopyCategory.category_id == category_id))
    if entry is not None:
        filters, sort = auto_copy.entry_filter(entry, app), auto_copy.entry_sort(entry, app)
        skipped = set(entry.skipped_offer_ids or [])
    else:
        filters, sort = auto_copy.common_filter(app), auto_copy.common_sort(app)
        skipped = set()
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
        if category_id in _replacement_refusals:
            return ("у категорії не лишилося лотів конкурентів, які вдалося б скопіювати "
                    f"(останній {_replacement_refusals[category_id]})")
        return "у категорії немає нових лотів конкурентів для заміни"

    last_refusal = None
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
                last_refusal = f"#{offer.offer_id}: {exc.message}"
                _replacement_refusals[category_id] = last_refusal
                continue
            if exc.status_code in (409, 429):
                return f"заміну відкладено: {exc.message}"
            return f"не вдалося опублікувати заміну: {exc.message}"
        publication.replaced_by_offer_id = result.get("offer_id")
        db.commit()
        return None
    if last_refusal:
        return f"лоти конкурентів не вдалося скопіювати (останній {last_refusal}), спробую пізніше"
    return "найближчі лоти конкурентів не підійшли для копіювання, спробую пізніше"


def _announce_replaced(db: Session, publication: Publication, draft: ListingDraft,
                       notify: Notify | None) -> None:
    logger.info("Replaced copy %s by %s: original %s is gone.",
                publication.funpay_offer_id, publication.replaced_by_offer_id, draft.source_offer_id)
    if notify and wants_notification(db, "replaced"):
        notify(
            f"🔄 Замінено: оригінал конкурента #{draft.source_offer_id} зник, тож твій лот "
            f"#{publication.funpay_offer_id} видалено, а замість нього опубліковано #{publication.replaced_by_offer_id}."
        )


def _publish_after_deletion(db: Session, client: FunPayClient, publication: Publication,
                            draft: ListingDraft, notify: Notify | None) -> str | None:
    """Second half of the "delete first" order: publish the replacement."""
    reason = _publish_replacement(db, client, publication, draft)
    if reason:
        return reason
    publication.replaced_at = _now()
    publication.replacement_pending = False
    publication.replacement_note = None
    publication.replacement_note_at = None
    db.commit()
    _announce_replaced(db, publication, draft, notify)
    return None


def _replace_delete_first(db: Session, client: FunPayClient, publication: Publication,
                          draft: ListingDraft, notify: Notify | None) -> str | None:
    """Delete the old lot (this frees a slot in a full category), then publish.

    Safeguards: nothing is deleted when FunPay is unreachable or rate limiting,
    or when the category has no candidate offers. If the category's form of a
    new lot is not offered (the usual sign of a full category) the candidates
    cannot be read yet: the deletion goes ahead, because it is what frees the
    place. A failed publication is retried on the next passes
    (`replacement_pending`).
    """
    try:
        pool = _replacement_candidates(db, client, draft.funpay_subcategory_id)
    except MarketError:
        pool = []
    except PublishError as exc:
        if NO_FORM_MARKER not in exc.message:
            return f"не вдалося знайти заміну: {exc.message}"
        pool = None  # unknown: the form of a new lot is hidden until a slot is free
    if pool is not None and not pool:
        return "у категорії немає нових лотів конкурентів для заміни"

    with publish_pacing.try_exclusive_publish() as acquired:
        if not acquired:
            return "старий лот видалю наступного разу (зараз іде публікація)"
        try:
            delete_offer(client, publication.funpay_node_id, publication.funpay_offer_id)
        except PublishError as exc:
            return f"FunPay не видалив старий лот: {exc.message}"

    now = _now()
    publication.offer_state = "deleted"
    publication.offer_checked_at = now
    publication.replacement_pending = True
    db.commit()

    reason = _publish_after_deletion(db, client, publication, draft, notify)
    if reason and notify and wants_notification(db, "replaced"):
        notify(f"🗑 Старий лот #{publication.funpay_offer_id} видалено, нову публікацію відкладено: "
               f"{reason}. Повторю.")
    return reason


def _try_replace(
    db: Session,
    client: FunPayClient,
    publication: Publication,
    draft: ListingDraft,
    notify: Notify | None,
) -> str | None:
    """Replace a copy whose original vanished.

    Default order: publish the new copy, then delete the old one, so a failed
    copy never leaves the category with one lot less. With "delete first" on,
    the old lot goes first (see _replace_delete_first). Returns why it did not
    finish, or None when done.
    """
    if not funpay_session.ensure(client, notify):
        return "сесія FunPay недійсна — онови FUNPAY_GOLDEN_KEY"

    if publication.replaced_by_offer_id is None and delete_first_enabled(db):
        return _replace_delete_first(db, client, publication, draft, notify)

    if publication.replaced_by_offer_id is None:
        reason = _publish_replacement(db, client, publication, draft)
        if reason:
            return reason

    if not _replacement_is_available(
        client, publication.funpay_node_id, publication.replaced_by_offer_id
    ):
        return (f"новий лот #{publication.replaced_by_offer_id} ще не вдалося підтвердити "
                "як доступний та активний; старий лот залишено")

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
    publication.replacement_note = None
    publication.replacement_note_at = None
    db.commit()
    _announce_replaced(db, publication, draft, notify)
    return None


def _replacement_is_available(client: FunPayClient, node_id: int, offer_id: int) -> bool:
    """Require the linked replacement to remain visible and active before deletion."""
    try:
        offer = next(
            (item for item in client.get_own_offers(node_id) if item.offer_id == offer_id),
            None,
        )
    except Exception:
        logger.warning("Could not verify replacement offer %s before deleting old offer", offer_id)
        return False
    return offer is not None and offer.is_active


def _classify_paced(client: FunPayClient, offer_id: int) -> str:
    try:
        state = classify(client, offer_id)
    except RateLimited:
        _probe_pacer.record_rate_limit()
        raise
    if state in (ALIVE, GONE):
        _probe_pacer.record_success()
    return state


def _classify_due_items(client, items, concurrency: int, sleep):
    """Check a batch concurrently, with bounded workers and global request pacing."""
    outcomes_by_index: dict[int, tuple[Publication, ListingDraft, str]] = {}
    rate_limited = False
    concurrency = max(1, concurrency)
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="original-watch") as pool:
        for offset in range(0, len(items), concurrency):
            batch = items[offset:offset + concurrency]
            futures = {}
            batch_limited = False
            for index, (_publication, draft) in enumerate(batch):
                try:
                    _probe_pacer.wait_turn(sleep)
                except RateLimited:
                    batch_limited = True
                    break
                absolute_index = offset + index
                futures[pool.submit(_classify_paced, client, draft.source_offer_id)] = absolute_index
                # If a request just hit 429, do not enqueue more work. At most
                # one additional request can race with this completion check.
                completed = [future for future in futures if future.done()]
                for future in completed:
                    pos = futures.pop(future)
                    p, d = items[pos]
                    try:
                        outcomes_by_index[pos] = (p, d, future.result())
                    except RateLimited:
                        batch_limited = True
                if batch_limited:
                    break
            for future in as_completed(futures):
                absolute_index = futures[future]
                publication, draft = items[absolute_index]
                try:
                    state = future.result()
                except RateLimited:
                    batch_limited = True
                    continue
                outcomes_by_index[absolute_index] = (publication, draft, state)
            if batch_limited:
                rate_limited = True
                break
    return [outcomes_by_index[index] for index in sorted(outcomes_by_index)], rate_limited


def run_pass(
    db: Session,
    client: FunPayClient,
    notify: Notify | None = None,
    *,
    limit: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> WatchResult:
    """One pass over the originals that are due. Only one pass runs at a time."""
    if not _pass_lock.acquire(blocking=False):
        busy = WatchResult()
        busy.notes.append("перевірка вже виконується")
        return busy
    try:
        with _distributed_pass_lock(db) as acquired:
            if not acquired:
                busy = WatchResult()
                busy.notes.append("перевірка вже виконується в іншому процесі")
                return busy
            return _run_pass(db, client, notify, limit=limit, sleep=sleep)
    finally:
        _pass_lock.release()


def _run_pass(
    db: Session,
    client: FunPayClient,
    notify: Notify | None,
    *,
    limit: int | None,
    sleep: Callable[[float], None],
) -> WatchResult:
    result = WatchResult()
    mode = get_mode(db)
    if mode == "off":
        result.notes.append("режим вимкнено")
        return result

    items = due_items(db, limit)
    outcomes, result.rate_limited = _classify_due_items(
        client,
        items,
        concurrency=max(1, min(16, int(settings.ORIGINAL_WATCH_MAX_CONCURRENCY))),
        sleep=sleep,
    )
    if result.rate_limited:
        result.notes.append("FunPay відповів 429 — перевірку призупинено")
    result.checked = len(outcomes)

    # A batch where most originals "vanish" at once points at FunPay itself.
    gone_now = sum(1 for _, _, state in outcomes if state == GONE)
    if gone_now >= MASS_GONE_MIN and gone_now / len(outcomes) >= MASS_GONE_SHARE:
        result.anomaly = True
        result.anomaly_gone = gone_now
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

    attempts = 0
    for publication, draft, state in outcomes:
        now = _now()
        publication.original_checked_at = now
        if state == ALIVE:
            result.alive += 1
            publication.original_state = ALIVE
            publication.original_gone_checks = 0
            publication.original_next_check_at = now + check_interval(publication.id)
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
                publication.original_next_check_at = now + check_interval(publication.id)
                db.commit()
                if first_time and notify and wants_notification(db, "original_gone"):
                    notify(
                        f"⚠️ Оригінал #{draft.source_offer_id} зник з FunPay: твій {_label(publication, draft)} "
                        + ("буде замінено." if mode == "replace" else "потребує уваги.")
                    )
                if mode == "replace" and not result.rate_limited \
                        and attempts < MAX_REPLACEMENTS_PER_PASS:
                    attempts += 1
                    reason = _try_replace(db, client, publication, draft, notify)
                    if reason is None:
                        result.replaced += 1
                    else:
                        # Kept on the copy, so the reason is visible in Settings
                        # and not only in the first Telegram message.
                        publication.replacement_note = reason[:1000]
                        publication.replacement_note_at = _now()
                        result.notes.append(f"{_label(publication, draft)}: не замінено — {reason}")
                        if first_time and notify and wants_notification(db, "original_gone"):
                            notify(f"ℹ️ {_label(publication, draft)} не замінено: {reason}.")
                        publication.original_next_check_at = now + UNKNOWN_RETRY
                elif mode == "replace" and result.rate_limited:
                    # A confirmed disappearance still needs replacement, but
                    # do not start a publish while FunPay is rate limiting.
                    publication.original_next_check_at = now + UNKNOWN_RETRY
        db.commit()

    if mode == "replace" and not result.rate_limited:
        for publication, draft in pending_items(db, MAX_REPLACEMENTS_PER_PASS - attempts):
            reason = None
            if not funpay_session.ensure(client, notify):
                reason = "сесія FunPay недійсна — онови FUNPAY_GOLDEN_KEY"
            else:
                reason = _publish_after_deletion(db, client, publication, draft, notify)
            if reason is None:
                result.replaced += 1
            else:
                publication.replacement_note = reason[:1000]
                publication.replacement_note_at = _now()
                publication.original_next_check_at = _now() + UNKNOWN_RETRY
                result.notes.append(f"{_label(publication, draft)}: заміну ще не опубліковано — {reason}")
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
        "pending": len(db.scalars(select(Publication.id).where(
            Publication.replacement_pending.is_(True), Publication.replaced_at.is_(None))).all()),
    }
