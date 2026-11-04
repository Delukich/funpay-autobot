import pytest

from app.integrations.funpay.client import (
    FunPayClient,
    _AppDataParser,
)


def test_parse_app_data():
    html = (
        '<html><body data-app-data="'
        '{&quot;userId&quot;:21909547,&quot;locale&quot;:&quot;uk&quot;}'
        '"></body></html>'
    )

    parser = _AppDataParser()
    parser.feed(html)

    assert parser.data == {"userId": 21909547, "locale": "uk"}


def test_parse_missing_app_data():
    parser = _AppDataParser()
    parser.feed("<html><body></body></html>")

    assert parser.data is None


def test_parse_invalid_app_data():
    parser = _AppDataParser()
    parser.feed('<html><body data-app-data="not-json"></body></html>')

    assert parser.data is None


def test_client_rejects_empty_key():
    with pytest.raises(ValueError, match="not configured"):
        FunPayClient("")


def test_account_info_from_mocked_response(monkeypatch):
    html = (
        '<html><body data-app-data="'
        '{&quot;userId&quot;:21909547,&quot;locale&quot;:&quot;uk&quot;}'
        '"></body></html>'
    )

    class FakeResponse:
        text = html

        def raise_for_status(self):
            pass

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def close(self):
            pass

        def get(self, url):
            assert url == FunPayClient.BASE_URL
            return FakeResponse()

    monkeypatch.setattr(
        "app.integrations.funpay.client.httpx.Client",
        FakeClient,
    )

    with FunPayClient("test-key") as client:
        account = client.get_account_info()

    assert account.user_id == 21909547
    assert account.locale == "uk"
    assert account.authenticated is True



def test_get_offer_detail_uses_offer_url_and_parses_html(monkeypatch):
    html = """
    <div class="product-page product-page-with-chat">
        <div data-offer="lot:29228318" data-seller="9542931"></div>
        <div class="media-user-name">test_seller</div>
        <span class="offer-header-auto-dlv-label">Auto delivery</span>
    </div>
    """

    client = FunPayClient("test-key")
    requested_urls = []

    def fake_get_page(url):
        requested_urls.append(url)
        return html

    monkeypatch.setattr(client, "_get_page", fake_get_page)

    detail = client.get_offer_detail(29228318)

    assert requested_urls == [
        "https://funpay.com/uk/lots/offer?id=29228318"
    ]
    assert detail.offer_id == 29228318
    assert detail.seller_id == "9542931"
    assert detail.seller == "test_seller"
    assert detail.auto_delivery is True

    client.close()


@pytest.mark.parametrize("offer_id", [0, -1, True, "123"])
def test_offer_detail_url_rejects_invalid_id(offer_id):
    client = FunPayClient("test-key")

    with pytest.raises(ValueError, match="positive integer"):
        client.offer_detail_url(offer_id)

    client.close()
