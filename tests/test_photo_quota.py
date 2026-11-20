from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from app.core.errors import ServiceError
from app.integrations.funpay.client import FunPayClient, PhotoQuotaExceeded
from app.services import competitor_copy

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png"
TEXTS = {"ru": {"title": "Назва", "description": "Опис"},
         "en": {"title": "Title", "description": "Description"}}


def test_the_client_recognises_funpays_upload_quota():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, content=PNG)
        return httpx.Response(400, json={"msg": "Превышено максимальное количество загрузок."})

    client = FunPayClient("test-cookie", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(PhotoQuotaExceeded, match="HTTP 400"):
            client.copy_offer_images(["https://sfunpay.com/a.png"], 1706)
    finally:
        client.close()


class FakeDB:
    def __init__(self, allow=False, max_photos=None):
        self.allow, self.max_photos = allow, max_photos

    def get(self, model, key):
        return SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44, copy_price_multiplier=None,
                               copy_without_photos_on_failure=self.allow, copy_max_photos=self.max_photos)

    def scalar(self, statement):
        return None


def run_copy(monkeypatch, db, images, upload):
    source = SimpleNamespace(
        market=SimpleNamespace(title="Src", price=Decimal("3"), params={}, amount="1"),
        detail=SimpleNamespace(short_description="S", description="F", params={}, images=images),
        category="Cat", game="Game", node_id=44,
    )
    form = SimpleNamespace(get=lambda name: None, fields=[])

    class Client:
        def copy_offer_images(self, urls, node_id, pause_seconds=None):
            return upload(urls)

        def get_own_offers(self, node_id):
            raise ServiceError("reached the save step", 418)

    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr(competitor_copy, "cached_page_and_form", lambda client, category_id, node_id: (None, form))
    monkeypatch.setattr(competitor_copy, "load_source_offer", lambda *a, **k: source)
    monkeypatch.setattr(competitor_copy, "_map_source_params", lambda s, p, f: {})
    monkeypatch.setattr(competitor_copy, "get_readiness_errors", lambda db, draft: [])
    monkeypatch.setattr(competitor_copy, "build_offer_values", lambda form, request: {})
    competitor_copy._copy_and_publish_source_offer_locked(db, Client(), 1706, 1, TEXTS)


@pytest.fixture(autouse=True)
def clean_quota():
    competitor_copy.reset_photo_quota()
    yield
    competitor_copy.reset_photo_quota()


def quota_error(urls):
    raise PhotoQuotaExceeded(
        "FunPay відповів HTTP 400 на завантаження фото 1 з 1: Превышено максимальное количество загрузок.")


def test_only_the_first_photos_are_moved(monkeypatch):
    seen = []

    def upload(urls):
        seen.append(list(urls))
        return "1,2"

    with pytest.raises(ServiceError, match="reached the save step"):
        run_copy(monkeypatch, FakeDB(max_photos=2), ["a", "b", "c", "d"], upload)
    assert seen == [["a", "b"]]  # a limit of 2 takes the first two


def test_the_default_is_three_photos_and_zero_means_none(monkeypatch):
    seen = []

    def upload(urls):
        seen.append(list(urls))
        return "1"

    with pytest.raises(ServiceError, match="reached the save step"):
        run_copy(monkeypatch, FakeDB(), ["a", "b", "c", "d", "e"], upload)
    assert seen == [["a", "b", "c"]]
    seen.clear()
    with pytest.raises(ServiceError, match="reached the save step"):
        run_copy(monkeypatch, FakeDB(max_photos=0), ["a", "b"], upload)
    assert seen == []  # no photos at all: no upload is even tried


def test_after_the_quota_message_photos_are_not_tried_again_for_a_while(monkeypatch):
    calls = []

    def upload(urls):
        calls.append(urls)
        return quota_error(urls)

    # With the "publish without photos" option the copy goes on, and later copies skip the upload.
    for _ in range(3):
        with pytest.raises(ServiceError, match="reached the save step"):
            run_copy(monkeypatch, FakeDB(allow=True), ["a"], upload)
    assert len(calls) == 1
    assert competitor_copy.photo_quota_left() > 0


def test_without_the_option_a_quota_waits_instead_of_failing_the_offer(monkeypatch):
    with pytest.raises(competitor_copy.PhotoQuotaPause):
        run_copy(monkeypatch, FakeDB(allow=False), ["a"], quota_error)
    # The pause also covers the next copies, without touching FunPay.
    calls = []

    def upload(urls):
        calls.append(urls)
        return "1"

    with pytest.raises(competitor_copy.PhotoQuotaPause):
        run_copy(monkeypatch, FakeDB(allow=False), ["a"], upload)
    assert calls == []


def test_settings_api_has_the_photo_count(client):
    state = client.get("/api/auto-copy").json()
    assert state["max_photos"] == 3
    assert client.put("/api/auto-copy/photos", json={"max_photos": 5}).json()["max_photos"] == 5
    assert client.put("/api/auto-copy/photos", json={"max_photos": 11}).status_code == 422
