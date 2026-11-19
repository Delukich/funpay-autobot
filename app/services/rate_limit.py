"""Short retries for FunPay's HTTP 429 (too many requests)."""

import time
from datetime import datetime, timedelta, timezone
from typing import Callable, TypeVar

import httpx

from app.services.funpay_publisher import TransientPublishError, funpay_errors

T = TypeVar("T")

# Right after the server starts FunPay often answers 429 because the background
# jobs and the page ask it at the same moment. A short wait is enough.
DEFAULT_DELAYS = (3.0, 6.0)


def call_with_rate_limit_retry(func: Callable[[], T], delays: tuple[float, ...] = DEFAULT_DELAYS) -> T:
    """Run func with FunPay errors translated; wait and retry only on HTTP 429."""
    for delay in (*delays, None):
        try:
            with funpay_errors():
                return func()
        except TransientPublishError as exc:
            cause = exc.__cause__
            limited = isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code == 429
            if not limited or delay is None:
                raise
            time.sleep(delay)
    raise AssertionError("unreachable")


class RateLimitBackoff:
    """How long a background job stays away after FunPay answered 429.

    The first 429 (often just a burst right after the start) costs a short
    pause; repeated ones within `quiet_for` grow it to the full pause.
    """

    def __init__(self, steps: tuple[timedelta, ...] = (
        timedelta(minutes=3), timedelta(minutes=6), timedelta(minutes=15),
    ), quiet_for: timedelta = timedelta(minutes=30)):
        self.steps = steps
        self.quiet_for = quiet_for
        self._count = 0
        self._last: datetime | None = None

    def next_pause(self) -> timedelta:
        now = datetime.now(timezone.utc)
        if self._last is None or now - self._last > self.quiet_for:
            self._count = 0
        pause = self.steps[min(self._count, len(self.steps) - 1)]
        self._count += 1
        self._last = now
        return pause

    def reset(self) -> None:
        self._count, self._last = 0, None
