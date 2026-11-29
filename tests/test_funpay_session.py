from types import SimpleNamespace

import pytest

from app.jobs import monitor
from app.services import auto_copy, funpay_session as fs, original_watch as ow


class Account:
    def __init__(self, user_ids):
        self.user_ids = list(user_ids)
        self.calls = 0

    def get_account_info(self):
        self.calls += 1
        value = self.user_ids.pop(0) if len(self.user_ids) > 1 else self.user_ids[0]
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(user_id=value, authenticated=value > 0)


@pytest.fixture(autouse=True)
def no_confirmation_delay(monkeypatch):
    monkeypatch.setattr(fs, "CONFIRM_DELAY_SECONDS", 0)


def test_logged_in_result_is_cached():
    client = Account([555])
    assert fs.ensure(client) is True and fs.ensure(client) is True
    assert client.calls == 1
    assert fs.status()["ok"] is True and fs.status()["message"] is None


def test_logged_out_is_reported_once_and_rechecked_after_a_minute(monkeypatch):
    client, alerts = Account([0] * 6 + [777]), []  # each round asks three times
    assert fs.ensure(client, alerts.append) is False
    assert fs.ensure(client, alerts.append) is False  # cached, no new request
    assert client.calls == 3 and len(alerts) == 1 and "golden_key" in alerts[0]
    assert fs.status()["ok"] is False and "FUNPAY_GOLDEN_KEY" in fs.status()["message"]

    clock = {"now": fs.time.monotonic()}
    monkeypatch.setattr(fs.time, "monotonic", lambda: clock["now"] + fs.BAD_TTL_SECONDS + 1)
    assert fs.ensure(client, alerts.append) is False  # still logged out: no second alert
    assert len(alerts) == 1
    monkeypatch.setattr(fs.time, "monotonic", lambda: clock["now"] + 2 * fs.BAD_TTL_SECONDS + 2)
    assert fs.ensure(client, alerts.append) is True  # a fresh key works again
    assert fs.status()["ok"] is True


def test_network_failure_is_unknown_not_logged_out():
    client = Account([OSError("network down")])
    assert fs.ensure(client) is False  # the job skips this round...
    assert fs.status()["ok"] is None   # ...but nothing is claimed about the key


def test_record_feeds_the_status():
    fs.record(False)
    assert fs.status()["ok"] is False
    fs.record(True)
    assert fs.status()["ok"] is True


def test_status_endpoint(client):
    assert client.get("/api/settings/funpay/session").json()["ok"] is None
    fs.record(False)
    data = client.get("/api/settings/funpay/session").json()
    assert data["ok"] is False and "golden_key" in data["message"]


def test_funpay_status_get_does_not_check_authenticated_client(client, monkeypatch):
    from app.api import settings as settings_api

    monkeypatch.setattr(settings_api.settings, "FUNPAY_GOLDEN_KEY", "test-key")

    class UnexpectedClient:
        def __init__(self, *args, **kwargs):
            pytest.fail("GET status must not create an authenticated FunPay client")

    monkeypatch.setattr(settings_api, "FunPayClient", UnexpectedClient)

    response = client.get("/api/settings/funpay/status")

    assert response.status_code == 200
    assert response.json()["configured"] is True
    assert response.json()["authenticated"] is None


def test_funpay_status_post_checks_session_when_explicitly_requested(client, monkeypatch):
    from app.api import settings as settings_api

    monkeypatch.setattr(settings_api.settings, "FUNPAY_GOLDEN_KEY", "test-key")

    class FakeFunPayClient:
        def __init__(self, key):
            assert key == "test-key"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_account_info(self):
            return SimpleNamespace(authenticated=True, user_id=123, locale="uk")

    monkeypatch.setattr(settings_api, "FunPayClient", FakeFunPayClient)

    response = client.post("/api/settings/funpay/status")

    assert response.status_code == 200
    assert response.json() == {
        "configured": True,
        "authenticated": True,
        "user_id": 123,
        "locale": "uk",
        "message": "З'єднання з FunPay успішне.",
    }


def test_monitor_does_nothing_with_a_logged_out_session(monkeypatch):
    called = []

    class Ctx:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return Account([0])

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(monitor, "SessionLocal", Ctx)
    monkeypatch.setattr(monitor, "FunPayClient", Ctx)
    monkeypatch.setattr(monitor, "check_offers", lambda *a, **k: called.append("offers"))
    monkeypatch.setattr(monitor, "sync_orders", lambda *a, **k: called.append("orders"))
    monkeypatch.setattr(monitor, "notify", lambda text: None)
    monitor.run_monitor_once("key")
    assert called == []  # no false "all lots vanished"


def test_auto_copy_pauses_when_logged_out(api_session_factory, catalog):
    from app.db.models import AppSettings, AutoCopyCategory

    with api_session_factory() as db:
        db.add(AppSettings(id=1, auto_copy_enabled=True))
        db.add(AutoCopyCategory(category_id=catalog["active"]))
        db.commit()
        outcome = auto_copy.run_auto_copy_once(db, Account([0]))
    assert outcome.startswith("paused") and "FUNPAY_GOLDEN_KEY" in outcome


def test_replacement_is_refused_when_logged_out(api_session_factory, catalog, monkeypatch):
    from tests.test_original_watch import add_copy, FakeClient, GONE

    deleted = []
    monkeypatch.setattr(ow, "delete_offer", lambda *a: deleted.append(a))
    with api_session_factory() as db:
        from app.db.models import AppSettings, AutoCopyCategory, Publication
        db.add(AppSettings(id=1, original_watch_mode="replace", auto_copy_enabled=True))
        db.add(AutoCopyCategory(category_id=catalog["active"]))
        pub = add_copy(db, 70, 1001, catalog["active"], original_gone_checks=1)
        db.get(Publication, pub).original_next_check_at = None
        db.commit()

        class LoggedOut(FakeClient):
            def get_account_info(self):
                return SimpleNamespace(user_id=0, authenticated=False)

        result = ow.run_pass(db, LoggedOut({70: [GONE]}), lambda text: None, sleep=lambda s: None)
    assert deleted == [] and result.replaced == 0
    assert any("сесія FunPay недійсна" in note for note in result.notes)


def test_a_single_logged_out_page_is_not_an_alert():
    client, alerts = Account([0, 555]), []  # FunPay once served the anonymous page
    assert fs.ensure(client, alerts.append) is True
    assert alerts == [] and fs.status()["ok"] is True
    assert client.calls == 2
