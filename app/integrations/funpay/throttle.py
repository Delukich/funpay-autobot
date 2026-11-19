"""One queue for every request to funpay.com made by this process.

The background jobs (monitor, original watch, auto-copy), the web panel and the
Telegram bot all talk to FunPay at the same time. Each of them alone stays
polite, but together they could send a burst that FunPay answers with HTTP 429.
This throttle spaces ALL requests evenly and, when FunPay still answers 429,
slows everyone down at once and speeds up again gradually.
"""

import threading
import time
from typing import Callable

# After this many successful answers in a row the gap shrinks one step.
RECOVER_AFTER = 20
RECOVER_FACTOR = 0.8
# Gap right after a 429, and the longest gap ever used.
GAP_AFTER_RATE_LIMIT = 1.0
MAX_GAP = 3.0


class RequestThrottle:
    def __init__(
        self,
        base_gap: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._lock = threading.Lock()
        self._clock = clock
        self._sleep = sleep
        self.reset(base_gap)

    def reset(self, base_gap: float | None = None) -> None:
        with self._lock:
            if base_gap is not None:
                self.base_gap = max(0.0, float(base_gap))
            self.gap = self.base_gap
            self._next_at = 0.0
            self._successes = 0

    def acquire(self) -> float:
        """Wait for this request's turn; returns how long it waited."""
        with self._lock:
            now = self._clock()
            start = max(now, self._next_at)
            self._next_at = start + self.gap
            delay = start - now
        if delay > 0:
            self._sleep(delay)
        return delay

    def observe(self, status_code: int) -> None:
        """Adjust the pace from FunPay's answer."""
        with self._lock:
            if status_code == 429:
                self.gap = min(MAX_GAP, max(self.gap * 2, GAP_AFTER_RATE_LIMIT))
                self._successes = 0
                return
            if status_code >= 500:
                return
            self._successes += 1
            if self._successes >= RECOVER_AFTER and self.gap > self.base_gap:
                self.gap = max(self.base_gap, self.gap * RECOVER_FACTOR)
                self._successes = 0


def _configured_gap() -> float:
    from app.core.config import settings

    return float(getattr(settings, "FUNPAY_MIN_REQUEST_INTERVAL_SECONDS", 0.25))


THROTTLE = RequestThrottle(_configured_gap())


def is_funpay_host(host: str | None) -> bool:
    host = (host or "").casefold().rstrip(".")
    return host == "funpay.com" or host.endswith(".funpay.com")
