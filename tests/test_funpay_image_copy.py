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
