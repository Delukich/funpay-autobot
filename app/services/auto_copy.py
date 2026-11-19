"""Background auto-copy: fill chosen categories with copies of competitor offers.

Each tick (see app/jobs/auto_copy.py) does at most ONE offer save on FunPay:

1. Nothing happens while auto-copy is off, or while the anti-spam pacing
   (random pause / daily limit, app/services/publish_pacing.py) says wait.
2. Categories are processed in `position` order. A category is finished when
   it has `target_count` live bot copies ("done"), FunPay refuses more offers
   ("limit"), or there is nothing left to copy ("exhausted"); then the next
   one is used.
3. Candidates are the market offers that pass the market-page filter,
   strongest first, minus own offers, already copied ones and skipped ones.

FunPay's per-category limit is detected from the refusal text (keywords) and,
as a fallback, from two refused saves in a row in the same category.
"""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ServiceError
from app.db.models import AppSettings, AutoCopyCategory, ListingDraft, Publication
from app.db.models.auto_copy import (
    AUTO_COPY_ACTIVE,
    AUTO_COPY_DONE,
    AUTO_COPY_ERROR,
    AUTO_COPY_EXHAUSTED,
    AUTO_COPY_LIMIT,
)
from app.integrations.funpay.client import FunPayClient
from app.services import funpay_session, publish_pacing
from app.services.notifications import notify
from app.services.competitor_copy import AIGenerationError, copy_and_publish_source_offer
from app.services.funpay_publisher import (
    UNCERTAIN_PUBLISH_MARKER,
    PublishError,
    TransientPublishError,
    funpay_errors,
)
from app.services.market import COPY_SORTS, MarketError, OfferFilter, copy_candidates
from app.services.rate_limit import RateLimitBackoff

logger = logging.getLogger(__name__)

LIMIT_KEYWORDS = (
    "лимит", "ліміт", "limit", "максимальн", "maximum", "не более", "не більше",
    "превыш", "перевищ", "exceed",
)
SAVE_FAILURES_AS_LIMIT = 2
# Unsuitable offers tried per tick; each costs a few FunPay page loads.
CANDIDATES_PER_TICK = 4
# The same skip reason this many times in a row = the category itself does not fit.
SAME_SKIP_REASON_STOP = 3
# The same offer failing with a FunPay-side error (photos, broken page...) this
# many times in a row is skipped, so one bad offer cannot block the category.
OFFER_FAILURES_BEFORE_SKIP = 3
AI_RETRY = timedelta(minutes=10)
FUNPAY_RETRY = timedelta(minutes=5)
# FunPay answered 429 Too Many Requests: the whole account is throttled; the
# pause grows 3 -> 6 -> 15 minutes while it keeps happening.
_rate_limit_backoff = RateLimitBackoff()

_own_user_id: str | None = None
_funpay_paused_until: datetime | None = None
# category_id -> recent skip reasons (in memory; a restart just starts over).
_skip_streaks: dict[int, list[str]] = {}
# (category_id, offer_id) -> consecutive FunPay-side failures of that offer.
_offer_failures: dict[tuple[int, int], int] = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def is_limit_message(text: str | None) -> bool:
    text = (text or "").casefold()
    return any(word in text for word in LIMIT_KEYWORDS)


def _is_rate_limited(message: str | None) -> bool:
    return "429" in (message or "")


def _pause_funpay(message: str) -> str:
    global _funpay_paused_until
    pause = _rate_limit_backoff.next_pause()
    _funpay_paused_until = _now() + pause
    logger.warning("Auto-copy paused for %s: FunPay rate limit (%s).", pause, message)
    return "FunPay rate limit (HTTP 429): auto-copy paused"


def reset_state() -> None:
    global _funpay_paused_until
    _funpay_paused_until = None
    _rate_limit_backoff.reset()
    _skip_streaks.clear()
    _offer_failures.clear()


FIELD_ERROR_MARKERS = (
    "заповніть усі поля", "заполните все поля", "fill in all", "fill out all",
    "занадто багато рядків", "слишком много строк", "too many lines",
    "порушенням наших правил", "нарушением наших правил",
)


def is_field_error(message: str | None) -> bool:
    """FunPay's answer names invalid fields: the offer, not the category, is the problem."""
    text = (message or "").casefold()
    return any(marker in text for marker in FIELD_ERROR_MARKERS)


def copied_count(db: Session, category_id: int) -> int:
    """Live offers the bot copied into this category."""
    return db.scalar(
        select(func.count(Publication.id))
        .join(ListingDraft, ListingDraft.id == Publication.draft_id)
        .where(
            ListingDraft.funpay_subcategory_id == category_id,
            ListingDraft.source_offer_id.is_not(None),
            ListingDraft.source_kind.is_distinct_from("own"),
            Publication.status == "published",
            Publication.offer_state.is_(None) | Publication.offer_state.not_in(("deleted", "missing")),
        )
    ) or 0


def _already_copied(db: Session, category_id: int) -> set[int]:
    return set(
        db.scalars(
            select(ListingDraft.source_offer_id).where(
                ListingDraft.funpay_subcategory_id == category_id,
                ListingDraft.source_offer_id.is_not(None),
            ListingDraft.source_kind.is_distinct_from("own"),
            )
        )
    )


def _own_seller_id(client: FunPayClient) -> str | None:
    global _own_user_id
    if _own_user_id is None:
        try:
            _own_user_id = str(client.get_account_info().user_id)
        except Exception:
            logger.warning("Auto-copy: could not read own FunPay user ID.")
            return None
    return _own_user_id


SORT_LABELS = {
    "strongest": "найсильніші продавці",
    "cheapest": "найдешевші",
    "reviews": "найбільше відгуків",
}


def common_filter_data(app: AppSettings | None) -> dict:
    """Criteria shared by every category without its own (else the market page filter)."""
    if app is not None and getattr(app, "auto_copy_filters", None) is not None:
        return dict(app.auto_copy_filters)
    return dict((app.market_filters if app else None) or {})


def common_sort(app: AppSettings | None) -> str:
    value = getattr(app, "auto_copy_sort", None) if app else None
    return value if value in COPY_SORTS else "strongest"


def _to_filter(data: dict) -> OfferFilter:
    from app.api.market import OfferFilterRead  # API schema parses saved JSON

    return OfferFilterRead(**data).to_filter()


def common_filter(app: AppSettings | None) -> OfferFilter:
    return _to_filter(common_filter_data(app))


def entry_filter_data(entry: AutoCopyCategory, app: AppSettings | None) -> dict:
    """The category's own criteria, or the common ones when it has none."""
    if entry.filters is not None:
        return dict(entry.filters)
    return common_filter_data(app)


def entry_filter(entry: AutoCopyCategory, app: AppSettings | None) -> OfferFilter:
    return _to_filter(entry_filter_data(entry, app))


def entry_sort(entry: AutoCopyCategory, app: AppSettings | None = None) -> str:
    """The category's own order of choice, or the common one."""
    return entry.sort_by if entry.sort_by in COPY_SORTS else common_sort(app)


def _num(value) -> str:
    text = format(value, "f") if not isinstance(value, (int, float)) else str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text


def criteria_summary(filters: OfferFilter, sort: str, currency: str | None = None) -> str:
    """Human-readable criteria, e.g. "★ від 4 · відгуків від 50 · ціна 1–10"."""
    parts = []

    def span(low, high, label, unit=""):
        if low is not None and high is not None:
            parts.append(f"{label} {_num(low)}–{_num(high)}{unit}")
        elif low is not None:
            parts.append(f"{label} від {_num(low)}{unit}")
        elif high is not None:
            parts.append(f"{label} до {_num(high)}{unit}")

    span(filters.min_rating, filters.max_rating, "рейтинг", "★")
    span(filters.min_reviews, filters.max_reviews, "відгуків")
    span(filters.min_price, filters.max_price, "ціна", f" {currency}" if currency else "")
    if filters.online_only:
        parts.append("лише онлайн")
    if filters.auto_delivery_only:
        parts.append("лише з автовидачею")
    if filters.skip_rentals:
        parts.append("без оренди")
    nicks, ids = filters.blocked
    if nicks or ids:
        parts.append(f"чорний список: {len(nicks) + len(ids)}")
    criteria = " · ".join(parts) if parts else "будь-які лоти"
    return f"{criteria} · порядок: {SORT_LABELS.get(sort, sort)}"


def own_seller_id(client: FunPayClient) -> str | None:
    return _own_seller_id(client)


def already_copied(db: Session, category_id: int) -> set[int]:
    return _already_copied(db, category_id)


def _skip(entry: AutoCopyCategory, offer_id: int, reason: str, streak: bool = True) -> bool:
    """Remember an unsuitable offer. True when the category should stop."""
    skipped = list(entry.skipped_offer_ids or [])
    if offer_id not in skipped:
        skipped.append(offer_id)
    entry.skipped_offer_ids = skipped
    entry.last_error = f"Лот #{offer_id} пропущено: {reason}"[:2000]
    if not streak:
        return False
    reasons = _skip_streaks.setdefault(entry.category_id, [])
    reasons.append(reason)
    del reasons[:-SAME_SKIP_REASON_STOP]
    if len(reasons) == SAME_SKIP_REASON_STOP and len(set(reasons)) == 1:
        _finish(entry, AUTO_COPY_ERROR,
                f"{SAME_SKIP_REASON_STOP} лоти поспіль не вдалося скопіювати з однієї причини: "
                f"{reason} Схоже, ця категорія поки не підтримується - перевір її або прибери з черги."[:2000])
        _skip_streaks.pop(entry.category_id, None)
        return True
    return False


def _finish(entry: AutoCopyCategory, status: str, message: str | None) -> None:
    entry.status = status
    entry.last_error = message
    logger.info("Auto-copy category %s -> %s. %s", entry.category_id, status, message or "")


def candidate_pool(db: Session, client: FunPayClient, entry: AutoCopyCategory, app: AppSettings):
    """Competitor offers the category may still copy, in copying order.

    Raises MarketError (nothing matches the criteria) or PublishError (FunPay).
    """
    with funpay_errors():
        candidates = copy_candidates(
            db, client, entry.category_id, entry_filter(entry, app), sort=entry_sort(entry, app)
        )
    excluded = _already_copied(db, entry.category_id) | set(entry.skipped_offer_ids or [])
    own = _own_seller_id(client)
    return [
        offer for offer in candidates
        if offer.offer_id not in excluded and not (own and offer.seller_id == own)
    ]


def reopen_category(db: Session, entry: AutoCopyCategory) -> None:
    """A slot was freed (a copy was removed): let the category copy again."""
    if entry.status in (AUTO_COPY_DONE, AUTO_COPY_LIMIT, AUTO_COPY_EXHAUSTED):
        entry.status = AUTO_COPY_ACTIVE
    entry.next_try_at = None
    entry.save_failures = 0
    entry.last_error = None
    db.commit()


def _work_on(db: Session, client: FunPayClient, entry: AutoCopyCategory,
             app: AppSettings) -> str | None:
    """Try to publish one copy in the category. None = category finished, go on."""
    entry.last_run_at = _now()
    db.commit()  # kept even if a later step rolls back
    if entry.target_count is not None and copied_count(db, entry.category_id) >= entry.target_count:
        _finish(entry, AUTO_COPY_DONE, None)
        db.commit()
        return None

    try:
        pool = candidate_pool(db, client, entry, app)
    except MarketError as exc:
        _finish(entry, AUTO_COPY_EXHAUSTED, exc.message)
        db.commit()
        return None
    except PublishError as exc:
        entry.last_error = exc.message
        if _is_rate_limited(exc.message):
            db.commit()
            return _pause_funpay(exc.message)
        entry.next_try_at = _now() + FUNPAY_RETRY
        db.commit()
        return f"category {entry.category_id}: FunPay unavailable"

    if not pool:
        _finish(entry, AUTO_COPY_EXHAUSTED, "Немає нових лотів конкурентів, які підходять під фільтр.")
        db.commit()
        return None

    for offer in pool[:CANDIDATES_PER_TICK]:
        saves_before = publish_pacing.save_total()
        try:
            with funpay_errors():
                result = copy_and_publish_source_offer(db, client, entry.category_id, offer.offer_id)
        except AIGenerationError as exc:
            db.rollback()
            entry.next_try_at = _now() + AI_RETRY
            entry.last_error = f"AI: {exc.message}"[:2000]
            db.commit()
            return f"category {entry.category_id}: AI unavailable"
        except TransientPublishError as exc:
            db.rollback()
            entry.last_error = exc.message
            if _is_rate_limited(exc.message):
                db.commit()
                return _pause_funpay(exc.message)
            entry.next_try_at = _now() + FUNPAY_RETRY
            db.commit()
            return f"category {entry.category_id}: FunPay unavailable"
        except ServiceError as exc:
            db.rollback()
            message = exc.message
            if exc.status_code == 429:  # pacing: another publish just happened
                return "waiting for pacing"
            if exc.status_code == 409 and "інший лот" in message:
                return "another publish in progress"
            saved = publish_pacing.save_total() > saves_before
            if not saved and _is_rate_limited(message):
                entry.last_error = message[:2000]
                db.commit()
                return _pause_funpay(message)
            if message.startswith(UNCERTAIN_PUBLISH_MARKER):
                _finish(entry, AUTO_COPY_ERROR, f"Лот #{offer.offer_id}: {message}"[:2000])
                db.commit()
                return f"category {entry.category_id}: uncertain result, paused"
            if saved and is_limit_message(message):
                _finish(entry, AUTO_COPY_LIMIT, f"FunPay: {message}"[:2000])
                db.commit()
                return f"category {entry.category_id}: FunPay limit"
            if saved and is_field_error(message):
                # FunPay rejected a field (text too long, wrong value...): this
                # offer's problem, not the category's limit.
                stop = _skip(entry, offer.offer_id, f"FunPay відхилив поле: {message}")
                db.commit()
                if stop:
                    return None
                return f"category {entry.category_id}: offer rejected by FunPay"
            if saved:
                # FunPay refused a real save; twice in a row = most likely the limit.
                entry.save_failures += 1
                _skip(entry, offer.offer_id, f"FunPay відмовив: {message}", streak=False)
                if entry.save_failures >= SAVE_FAILURES_AS_LIMIT:
                    _finish(entry, AUTO_COPY_LIMIT,
                            f"FunPay {entry.save_failures} рази поспіль відмовив зберегти лот "
                            f"(ймовірно, ліміт категорії). Остання відповідь: {message}"[:2000])
                db.commit()
                return f"category {entry.category_id}: save refused"
            if exc.status_code not in (404, 422):
                # FunPay failed (broken page, 5xx, wrong page under load): usually
                # not the offer's fault - retry the category later. But the same
                # offer failing again and again (e.g. its photos cannot be moved)
                # would block the whole category, so it is skipped after a few tries.
                key = (entry.category_id, offer.offer_id)
                _offer_failures[key] = _offer_failures.get(key, 0) + 1
                if _offer_failures[key] >= OFFER_FAILURES_BEFORE_SKIP:
                    _offer_failures.pop(key, None)
                    _skip(entry, offer.offer_id,
                          f"FunPay {OFFER_FAILURES_BEFORE_SKIP} рази поспіль відповів помилкою: {message}",
                          streak=False)
                    db.commit()
                    continue
                entry.next_try_at = _now() + FUNPAY_RETRY
                entry.last_error = f"FunPay: {message}"[:2000]
                db.commit()
                return f"category {entry.category_id}: FunPay error, retry later"
            # Problem of this particular offer (params, texts, form) - try another.
            stop = _skip(entry, offer.offer_id, message)
            db.commit()
            if stop:
                return None
            continue
        except Exception as exc:  # unexpected: pause the category, keep the loop alive
            db.rollback()
            logger.exception("Auto-copy failed for offer %s", offer.offer_id)
            entry.next_try_at = _now() + FUNPAY_RETRY
            entry.last_error = f"{type(exc).__name__}: {exc}"[:2000]
            db.commit()
            return f"category {entry.category_id}: unexpected error"

        entry.save_failures = 0
        entry.last_error = None
        _skip_streaks.pop(entry.category_id, None)
        _offer_failures.pop((entry.category_id, offer.offer_id), None)
        if entry.target_count is not None and copied_count(db, entry.category_id) >= entry.target_count:
            _finish(entry, AUTO_COPY_DONE, None)
        db.commit()
        logger.info("Auto-copy: offer %s copied into category %s as #%s.",
                    offer.offer_id, entry.category_id, result.get("offer_id"))
        return f"published #{result.get('offer_id')}"

    return f"category {entry.category_id}: skipped {min(len(pool), CANDIDATES_PER_TICK)} unsuitable offer(s)"


def run_auto_copy_once(db: Session, client: FunPayClient) -> str:
    app = db.get(AppSettings, 1)
    if app is None or not app.auto_copy_enabled:
        return "disabled"
    if _funpay_paused_until is not None and _funpay_paused_until > _now():
        left = int((_funpay_paused_until - _now()).total_seconds() // 60) + 1
        return f"waiting: FunPay rate limit, ~{left} min"
    reason = publish_pacing.blocking_reason(db)
    if reason:
        return f"waiting: {reason}"
    if not funpay_session.ensure(client, notify):
        return "paused: FunPay session is not logged in (update FUNPAY_GOLDEN_KEY)"

    now = _now()
    entries = db.scalars(
        select(AutoCopyCategory)
        .where(AutoCopyCategory.enabled.is_(True), AutoCopyCategory.status == AUTO_COPY_ACTIVE)
        .order_by(AutoCopyCategory.position, AutoCopyCategory.id)
    ).all()
    waiting = 0
    for entry in entries:
        if entry.next_try_at is not None and _aware(entry.next_try_at) > now:
            waiting += 1
            continue
        outcome = _work_on(db, client, entry, app)
        if outcome is not None:
            return outcome
    if waiting:
        return f"waiting: {waiting} category(ies) will retry later"
    return "idle: no active categories"
