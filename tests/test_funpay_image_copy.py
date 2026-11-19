import httpx
import pytest

from app.integrations.funpay.client import FunPayClient
from app.integrations.funpay.offers import FunPayPageError


PNG = b"\x89PNG\r\n\x1a\n" + b"fake-png"


def test_copy_images_downloads_without_auth_and_uploads_to_funpay():
    seen = []

    def handler(request):
        seen.append(request)
        if request.method == "GET":
            assert "golden_key" not in request.headers.get("cookie", "")
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        assert request.url.path == "/file/addOfferImage"
        assert request.headers["x-requested-with"] == "XMLHttpRequest"
        assert b'name="file_id"' in request.content
        assert b'filename="image-1.png"' in request.content
        return httpx.Response(200, json={"fileId": 12345})

    client = FunPayClient("test-cookie", transport=httpx.MockTransport(handler))
    try:
        assert client.copy_offer_images(["https://sfunpay.com/images/source.png"], 1706) == "12345"
    finally:
        client.close()
    assert [request.method for request in seen] == ["GET", "POST"]


def test_copy_images_rejects_non_funpay_url_before_request():
    client = FunPayClient("test-cookie", transport=httpx.MockTransport(
        lambda request: pytest.fail("No request should be made for an untrusted URL")))
    try:
        with pytest.raises(FunPayPageError, match="безпечним посиланням"):
            client.copy_offer_images(["https://example.com/image.png"], 1706)
    finally:
        client.close()


def test_copy_images_rejects_unsupported_or_oversized_content():
    unsupported = FunPayClient("test-cookie", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"not an image")))
    try:
        with pytest.raises(FunPayPageError, match="Формат фото"):
            unsupported.copy_offer_images(["https://sfunpay.com/image.bin"], 1706)
    finally:
        unsupported.close()

    oversized_data = b"\x89PNG\r\n\x1a\n" + b"x" * (FunPayClient.MAX_OFFER_IMAGE_BYTES + 1)
    oversized = FunPayClient("test-cookie", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=oversized_data)))
    try:
        with pytest.raises(FunPayPageError, match="завелике"):
            oversized.copy_offer_images(["https://sfunpay.com/image.png"], 1706)
    finally:
        oversized.close()


def test_an_upload_hit_by_rate_limit_is_retried_once(monkeypatch):
    import app.integrations.funpay.client as client_module

    monkeypatch.setattr(client_module, "UPLOAD_RETRY_SECONDS", 0)
    answers = iter([429, 200])

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, content=PNG)
        status = next(answers)
        return httpx.Response(status, json={"fileId": 777} if status == 200 else {})

    client = FunPayClient("test-cookie", transport=httpx.MockTransport(handler))
    try:
        assert client.copy_offer_images(["https://sfunpay.com/a.png"], 1706) == "777"
    finally:
        client.close()


def test_photo_errors_are_short_and_name_the_status(monkeypatch):
    import app.integrations.funpay.client as client_module

    monkeypatch.setattr(client_module, "UPLOAD_RETRY_SECONDS", 0)

    def rate_limited(request):
        if request.method == "GET":
            return httpx.Response(200, content=PNG)
        return httpx.Response(429)

    def missing(request):
        return httpx.Response(404)

    for handler, expected in ((rate_limited, "HTTP 429 на завантаження фото 1 з 2"),
                              (missing, "HTTP 404 на фото 1 з 2")):
        client = FunPayClient("test-cookie", transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(FunPayPageError) as error:
                client.copy_offer_images(["https://sfunpay.com/a.png", "https://sfunpay.com/b.png"], 1706)
        finally:
            client.close()
        assert expected in str(error.value)
        assert "mozilla" not in str(error.value).casefold()


def test_a_refused_upload_shows_funpays_own_reason():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, content=PNG)
        return httpx.Response(400, json={"msg": "Файл занадто великий"})

    client = FunPayClient("test-cookie", transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(FunPayPageError, match="HTTP 400 на завантаження фото 1 з 1: Файл занадто великий"):
            client.copy_offer_images(["https://sfunpay.com/a.png"], 1706)
    finally:
        client.close()


def test_photos_are_uploaded_with_a_pause_between_them(monkeypatch):
    import app.integrations.funpay.client as client_module
    from app.core.config import settings

    monkeypatch.setattr(settings, "PHOTO_UPLOAD_PAUSE_SECONDS", 4)
    pauses = []
    monkeypatch.setattr(client_module.time, "sleep", pauses.append)
    file_ids = iter(range(1, 10))

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, content=PNG)
        return httpx.Response(200, json={"fileId": next(file_ids)})

    client = FunPayClient("test-cookie", transport=httpx.MockTransport(handler))
    try:
        urls = [f"https://sfunpay.com/{n}.png" for n in range(3)]
        assert client.copy_offer_images(urls, 1706) == "1,2,3"
    finally:
        client.close()
    assert len(pauses) == 2  # between photos, not before the first
    assert all(4 <= pause <= 6 for pause in pauses)


def test_no_pause_when_the_setting_is_zero(monkeypatch):
    import app.integrations.funpay.client as client_module
    from app.core.config import settings

    monkeypatch.setattr(settings, "PHOTO_UPLOAD_PAUSE_SECONDS", 0)
    assert client_module.photo_upload_pause() == 0
