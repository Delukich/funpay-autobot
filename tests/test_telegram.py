import json
import logging

import httpx
import pytest

from app.integrations.telegram import TelegramError, TelegramNotifier
from app.services import notifications
from app.services.funpay_publisher import PublishResult, TransientPublishError
from tests.test_publication_worker import get_publication, run, session_factory  # noqa: F401


def transport(status=200, body=None, requests=None):
    def handler(request):
        if requests is not None:
            requests.append(request)
        return httpx.Response(status, json=body if body is not None else {"ok": True})

    return httpx.MockTransport(handler)


def test_send_message():
    requests = []
    TelegramNotifier("123:ABC", "42", transport=transport(requests=requests)).send("Привіт")

    request = requests[0]
    assert request.url == httpx.URL("https://api.telegram.org/bot123:ABC/sendMessage")
    assert json.loads(request.content) == {
        "chat_id": "42",
        "text": "Привіт",
        "disable_web_page_preview": True,
    }


def test_send_message_error_is_readable():
    notifier = TelegramNotifier(
        "123:ABC",
        "42",
        transport=transport(400, {"ok": False, "description": "Bad Request: chat not found"}),
    )

    with pytest.raises(TelegramError, match="chat not found"):
        notifier.send("x")


def test_bot_token_is_redacted_in_httpx_logs(caplog):
    with caplog.at_level(logging.INFO, logger="httpx"):
        TelegramNotifier("123:SECRET", "42", transport=transport()).send("x")

    assert "SECRET" not in caplog.text
    assert "/bot***/" in caplog.text


def test_notify_is_silent_without_config(monkeypatch):
    monkeypatch.setattr(notifications.settings, "TELEGRAM_BOT_TOKEN", None)
    notifications.notify("x")  # must not raise


def test_notify_swallows_errors(monkeypatch, caplog):
    monkeypatch.setattr(notifications.settings, "TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr(notifications.settings, "TELEGRAM_CHAT_ID", "1")

    def failing_send(self, text):
        raise TelegramError("Telegram відхилив повідомлення")

    monkeypatch.setattr(TelegramNotifier, "send", failing_send)

    notifications.notify("x")
    assert "Telegram notification failed" in caplog.text


def test_worker_notifies_success(session_factory):  # noqa: F811
    messages = []
    run(
        session_factory,
        lambda request: PublishResult(offer_id=80951666, url="https://funpay.com/x"),
        notify=messages.append,
    )

    assert len(messages) == 1
    assert messages[0].startswith("✅ Опубліковано на FunPay: Test listing")
    assert "Лот #80951666" in messages[0]


def test_worker_notifies_only_final_failure(session_factory):  # noqa: F811
    from datetime import datetime, timedelta, timezone

    from app.db.models import Publication

    messages = []

    def publisher(request):
        raise TransientPublishError("Немає зв'язку з FunPay.")

    run(session_factory, publisher, max_attempts=2, notify=messages.append)
    assert messages == []  # a retry is scheduled, nothing final yet

    with session_factory() as db:
        publication = db.get(Publication, get_publication(session_factory).id)
        publication.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    run(session_factory, publisher, max_attempts=2, notify=messages.append)

    assert len(messages) == 1
    assert messages[0].startswith("❌ Публікація #")
    assert "Немає зв'язку з FunPay." in messages[0]


def test_settings_test_endpoint_without_config(client, monkeypatch):
    monkeypatch.setattr(notifications.settings, "TELEGRAM_BOT_TOKEN", None)

    assert client.get("/api/settings/telegram/status").json() == {"configured": False}

    response = client.post("/api/settings/telegram/test")
    assert response.status_code == 502
    assert "TELEGRAM_BOT_TOKEN" in response.json()["detail"]


def test_settings_test_endpoint_sends(client, monkeypatch):
    monkeypatch.setattr(notifications.settings, "TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr(notifications.settings, "TELEGRAM_CHAT_ID", "1")
    sent = []
    monkeypatch.setattr(TelegramNotifier, "send", lambda self, text: sent.append(text))

    assert client.post("/api/settings/telegram/test").json() == {"sent": True}
    assert "тестове повідомлення" in sent[0]
