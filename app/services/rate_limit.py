"""Short retries for FunPay's HTTP 429 (too many requests)."""

import time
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
