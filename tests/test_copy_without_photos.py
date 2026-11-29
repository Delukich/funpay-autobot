import logging
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from app.core.errors import ServiceError
from app.services import competitor_copy

TEXTS = {"ru": {"title": "Назва", "description": "Опис"},
         "en": {"title": "Title", "description": "Description"}}


class FakeDB:
    def __init__(self, allow):
        self.allow = allow

    def get(self, model, key):
        return SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44,
                               copy_price_multiplier=None, copy_without_photos_on_failure=self.allow)

    def scalar(self, statement):
        return None


def run_copy(monkeypatch, allow, upload_error):
    source = SimpleNamespace(
        market=SimpleNamespace(title="Src", price=Decimal("3"), params={}, amount="1"),
        detail=SimpleNamespace(short_description="S", description="F", params={},
                               images=["https://sfunpay.com/a.jpg"]),
        category="Cat", game="Game", node_id=44,
    )
    form = SimpleNamespace(get=lambda name: None, fields=[])

    class Client:
        def copy_offer_images(self, urls, node_id, pause_seconds=None):
            raise upload_error

        def get_own_offers(self, node_id):
            raise ServiceError("reached the save step", 418)

    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr(competitor_copy, "cached_page_and_form", lambda client, category_id, node_id: (None, form))
    monkeypatch.setattr(competitor_copy, "load_source_offer", lambda *a, **k: source)
    monkeypatch.setattr(competitor_copy, "_map_source_params", lambda s, p, f: {})
    monkeypatch.setattr(competitor_copy, "get_readiness_errors", lambda db, draft: [])
    monkeypatch.setattr(competitor_copy, "build_offer_values", lambda form, request: {})
    competitor_copy._copy_and_publish_source_offer_locked(FakeDB(allow), Client(), 1706, 1, TEXTS)


def test_by_default_a_copy_is_not_published_without_photos(monkeypatch):
    with pytest.raises(ServiceError, match="Не вдалося перенести фото"):
        run_copy(monkeypatch, False, RuntimeError("FunPay відповів HTTP 400 на завантаження фото 1 з 1."))


def test_with_the_option_the_copy_goes_on_without_photos(monkeypatch):
    # It gets past the photos and reaches the save step.
    with pytest.raises(ServiceError, match="reached the save step"):
        run_copy(monkeypatch, True, RuntimeError("FunPay відповів HTTP 400 на завантаження фото 1 з 1."))


def test_a_rate_limit_still_waits_even_with_the_option(monkeypatch):
    with pytest.raises(ServiceError, match="429"):
        run_copy(monkeypatch, True, RuntimeError("FunPay відповів HTTP 429 на завантаження фото 1 з 1."))


@pytest.mark.parametrize(
    ("upload_error", "diagnostic", "localized_message"),
    [
        (
            httpx.HTTPStatusError(
                "server error",
                request=httpx.Request("POST", "https://funpay.com/file/addOfferImage"),
                response=httpx.Response(503),
            ),
            "FunPay returned HTTP 503 during image transfer.",
            "FunPay відповів HTTP 503.",
        ),
        (
            httpx.ConnectTimeout("network request details"),
            "FunPay image transfer transport error (ConnectTimeout).",
            "немає зв'язку з FunPay (ConnectTimeout).",
        ),
    ],
)
def test_photo_transfer_errors_log_in_english_and_stay_localized(
    monkeypatch, caplog, upload_error, diagnostic, localized_message
):
    monkeypatch.setattr(competitor_copy, "photo_quota_left", lambda: 0)

    with caplog.at_level(logging.WARNING, logger="app.services.competitor_copy"):
        with pytest.raises(ServiceError, match="reached the save step"):
            run_copy(monkeypatch, True, upload_error)

    log_message = next(
        record.getMessage()
        for record in caplog.records
        if record.name == "app.services.competitor_copy"
    )
    assert log_message == (
        "Offer 1 is copied without photos: "
        f"Competitor image transfer failed: {diagnostic}"
    )
    assert not any("\u0400" <= char <= "\u052f" for char in log_message)

    with pytest.raises(ServiceError) as error:
        run_copy(monkeypatch, False, upload_error)
    assert localized_message in str(error.value)


def test_the_option_is_saved_through_the_api(client):
    assert client.get("/api/auto-copy").json()["copy_without_photos"] is False
    assert client.put("/api/auto-copy/photos", json={"copy_without_photos": True}).json()["copy_without_photos"] is True
    assert client.get("/api/auto-copy").json()["copy_without_photos"] is True
