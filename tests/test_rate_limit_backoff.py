from datetime import timedelta

from app.services import auto_copy
from app.services.rate_limit import RateLimitBackoff


def test_pause_grows_with_repeated_rate_limits_and_resets_after_a_quiet_time():
    backoff = RateLimitBackoff()
    assert [backoff.next_pause() for _ in range(5)] == [
        timedelta(minutes=3), timedelta(minutes=6), timedelta(minutes=15),
        timedelta(minutes=15), timedelta(minutes=15),
    ]
    backoff._last -= timedelta(minutes=31)  # no 429 for a while
    assert backoff.next_pause() == timedelta(minutes=3)


def test_auto_copy_pause_starts_short_and_grows():
    auto_copy.reset_state()
    auto_copy._pause_funpay("HTTP 429")
    first = auto_copy._funpay_paused_until - auto_copy._now()
    auto_copy._pause_funpay("HTTP 429")
    second = auto_copy._funpay_paused_until - auto_copy._now()
    assert timedelta(minutes=2) < first <= timedelta(minutes=3)
    assert timedelta(minutes=5) < second <= timedelta(minutes=6)
    auto_copy.reset_state()
