"""Anti-spam pacing for creating offers on FunPay.

* Between two offer saves there is a RANDOM pause between the minimum and the
  maximum delay. The pause is derived from the time of the previous save, so
  it stays the same on every check and after a restart.
* At most `daily_limit` offers per rolling 24 hours (0 = unlimited).
* The values are set on the auto-copy page (stored in AppSettings); until then
  PUBLISH_MIN_DELAY_SECONDS / PUBLISH_MAX_DELAY_SECONDS / PUBLISH_DAILY_LIMIT
  from .env apply.
* Only one offer is published at a time across the copy button and the
  background queue (process-wide lock).
"""

import random
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import ServiceError
from app.db.models import AppSettings, Publication

_state_lock = threading.Lock()
_publish_lock = threading.Lock()
# Saves sent in this process (also uncertain ones that never got published_at).
_recent_saves: list[datetime] = []
# Total saves sent by this process (lets callers tell if a call reached FunPay).
_save_total = 0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def record_save() -> None:
    """Call right before an offer save request is sent to FunPay."""
    global _save_total
    now = _now()
    with _state_lock:
        _save_total += 1
        _recent_saves.append(now)
        cutoff = now - timedelta(days=1)
        _recent_saves[:] = [t for t in _recent_saves if t >= cutoff]


def save_total() -> int:
    with _state_lock:
        return _save_total


def reset() -> None:
    with _state_lock:
        _recent_saves.clear()


def _db_save_times(db: Session, since: datetime) -> list[datetime]:
    rows = db.scalars(
        select(Publication.published_at).where(
            Publication.published_at.is_not(None),
            Publication.published_at >= since,
        )
    )
    return [_aware(t) for t in rows]


def _last_save(db: Session) -> datetime | None:
    last_db = _aware(db.scalar(select(func.max(Publication.published_at))))
    with _state_lock:
        last_mem = max(_recent_saves, default=None)
    candidates = [t for t in (last_db, last_mem) if t is not None]
    return max(candidates, default=None)


@dataclass(frozen=True)
class PacingLimits:
    min_delay_seconds: float
    max_delay_seconds: float
    daily_limit: int
    from_ui: bool  # False = .env defaults


def limits(db: Session | None) -> PacingLimits:
    """Pause range and daily limit in effect (UI values over .env defaults)."""
    app = db.get(AppSettings, 1) if db is not None else None
    low = getattr(app, "publish_min_delay_seconds", None)
    high = getattr(app, "publish_max_delay_seconds", None)
    daily = getattr(app, "publish_daily_limit", None)
    from_ui = any(value is not None for value in (low, high, daily))
    low = settings.PUBLISH_MIN_DELAY_SECONDS if low is None else low
    high = settings.PUBLISH_MAX_DELAY_SECONDS if high is None else high
    daily = settings.PUBLISH_DAILY_LIMIT if daily is None else daily
    low = max(0.0, float(low))
    return PacingLimits(low, max(low, float(high)), max(0, int(daily)), from_ui)


def gap_after(saved_at: datetime, low: float | None = None, high: float | None = None) -> float:
    """Random but reproducible pause that follows a save made at `saved_at`."""
    low = max(0.0, settings.PUBLISH_MIN_DELAY_SECONDS if low is None else low)
    high = max(low, settings.PUBLISH_MAX_DELAY_SECONDS if high is None else high)
    seed = saved_at.astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    return random.Random(seed).uniform(low, high)


def wait_seconds(db: Session) -> float:
    last = _last_save(db)
    if last is None:
        return 0.0
    current = limits(db)
    ready_at = last + timedelta(seconds=gap_after(last, current.min_delay_seconds, current.max_delay_seconds))
    return max(0.0, (ready_at - _now()).total_seconds())


def saves_last_24h(db: Session) -> int:
    since = _now() - timedelta(days=1)
    times = {t.replace(microsecond=0) for t in _db_save_times(db, since)}
    with _state_lock:
        memory = [t for t in _recent_saves if t >= since]
    # A save in memory and its published_at (set seconds later) are one offer.
    extra = [t for t in memory if not any(abs((t - d).total_seconds()) < 600 for d in times)]
    return len(times) + len(extra)


def blocking_reason(db: Session) -> str | None:
    """Why a new offer may not be created right now (None when allowed)."""
    limit = limits(db).daily_limit
    if limit > 0:
        done = saves_last_24h(db)
        if done >= limit:
            return (
                f"Досягнуто ліміт {limit} публікацій за 24 години (захист від блокування FunPay). "
                "Змінити його можна на сторінці «Автокопіювання» → «Пауза і ліміт»."
            )
    wait = wait_seconds(db)
    if wait > 0:
        return (
            f"Антиспам-пауза: наступну публікацію можна зробити через {int(wait) + 1} с."
        )
    return None


def english_blocking_reason(reason: str) -> str | None:
    """Return an English diagnostic summary for a known pacing reason."""
    match = re.fullmatch(
        r"Антиспам-пауза: наступну публікацію можна зробити через (\d+) с\.",
        reason,
    )
    if match:
        return f"Anti-spam cooldown: next publication is available in {match.group(1)} s."

    match = re.fullmatch(
        r"Досягнуто ліміт (\d+) публікацій за 24 години "
        r"\(захист від блокування FunPay\)\. Змінити його можна на сторінці "
        r"«Автокопіювання» → «Пауза і ліміт»\.",
        reason,
    )
    if match:
        return (
            f"Daily publication limit of {match.group(1)} per 24 hours reached "
            "(FunPay rate-limit protection). Change it in Auto-copy > Pause and limit."
        )

    return None


def ensure_allowed(db: Session) -> None:
    reason = blocking_reason(db)
    if reason:
        raise ServiceError(reason, 429)


@contextmanager
def exclusive_publish():
    """Hold the single publishing slot or fail immediately with 409."""
    if not _publish_lock.acquire(blocking=False):
        raise ServiceError("Зараз уже публікується інший лот. Спробуй за хвилину.", 409)
    try:
        yield
    finally:
        _publish_lock.release()


@contextmanager
def try_exclusive_publish():
    """Like exclusive_publish, but yields False instead of raising when busy."""
    acquired = _publish_lock.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            _publish_lock.release()
