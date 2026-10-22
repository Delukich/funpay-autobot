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

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url):
            assert url == FunPayClient.BASE_URL
            return FakeResponse()

    monkeypatch.setattr(
        "app.integrations.funpay.client.httpx.Client",
        FakeClient,
    )

    account = FunPayClient("test-key").get_account_info()

    assert account.user_id == 21909547
    assert account.locale == "uk"
    assert account.authenticated is True
