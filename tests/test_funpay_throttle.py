import httpx

from app.integrations.funpay import throttle as throttle_module
from app.integrations.funpay.client import FunPayClient
from app.integrations.funpay.throttle import RequestThrottle, THROTTLE, is_funpay_host


class Clock:
    def __init__(self):
        self.now = 100.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 3))
        self.now += seconds


def make(base=0.25):
    clock = Clock()
    return RequestThrottle(base, clock=clock, sleep=clock.sleep), clock


def test_requests_at_the_same_moment_are_spaced_evenly():
    throttle, clock = make()
    for _ in range(3):
        throttle.acquire()
    assert clock.slept == [0.25, 0.25]  # the first goes at once


def test_idle_time_is_not_paid_back():
    throttle, clock = make()
    throttle.acquire()
    clock.now += 10  # nothing happened for a while
    assert throttle.acquire() == 0


def test_rate_limit_slows_everyone_and_successes_recover_the_pace():
    throttle, _ = make()
    throttle.observe(429)
    assert throttle.gap == throttle_module.GAP_AFTER_RATE_LIMIT
    throttle.observe(429)
    assert throttle.gap == 2.0
    for _ in range(10):
        throttle.observe(429)
    assert throttle.gap == throttle_module.MAX_GAP  # never slower than this
    for _ in range(throttle_module.RECOVER_AFTER * 30):
        throttle.observe(200)
    assert throttle.gap == 0.25  # back to the normal pace


def test_server_errors_do_not_change_the_pace():
    throttle, _ = make()
    throttle.observe(503)
    assert throttle.gap == 0.25


def test_only_funpay_hosts_are_queued():
    assert is_funpay_host("funpay.com") and is_funpay_host("www.funpay.com")
    assert not is_funpay_host("sfunpay.com") and not is_funpay_host("api.telegram.org")


def test_the_client_feeds_the_shared_queue():
    answers = iter([429, 200])

    def handler(request):
        return httpx.Response(next(answers), text="<html></html>")

    THROTTLE.reset(0)
    with FunPayClient("key", transport=httpx.MockTransport(handler)) as client:
        assert client.probe_offer(1)[0] == 429
        assert THROTTLE.gap == throttle_module.GAP_AFTER_RATE_LIMIT
    THROTTLE.reset(0)
