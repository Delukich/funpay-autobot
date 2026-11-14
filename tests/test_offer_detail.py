
from app.integrations.funpay.offer_detail import parse_offer_detail


OFFER_DETAIL_HTML = """
<div class="product-page product-page-with-chat">
    <div data-offer="lot:29228318" data-seller="9542931"></div>
    <div class="media-user-name">test_seller</div>
    <span class="offer-header-auto-dlv-label">Auto delivery</span>

    <div class="param-list">
        <div class="row">
            <div class="param-item">
                <h5>Arena:</h5>
                <div>1</div>
            </div>
            <div class="param-item">
                <h5>Level:</h5>
                <div>10</div>
            </div>
            <div class="param-item">
                <h5>Cups:</h5>
                <div>600</div>
            </div>
            <div class="param-item">
                <h5>Cards:</h5>
                <div>16</div>
            </div>
            <div class="param-item">
                <h5>Name change:</h5>
                <div>Yes</div>
            </div>
            <div class="param-item">
                <h5>Availability:</h5>
                <div>1 pc.</div>
            </div>
        </div>

        <div class="row">
            <div class="param-item">
                <h5>Balance deduction:</h5>
                <div>100</div>
            </div>
            <div class="param-item">
                <h5>Discount:</h5>
                <div>10%</div>
            </div>
        </div>

        <div class="param-item">
            <h5>\u041a\u043e\u0440\u043e\u0442\u043a\u0438\u0439 \u043e\u043f\u0438\u0441:</h5>
            <div>Short description text</div>
        </div>
        <div class="param-item">
            <h5>\u0414\u043e\u043a\u043b\u0430\u0434\u043d\u0438\u0439 \u043e\u043f\u0438\u0441:</h5>
            <div>Full description text</div>
        </div>
    </div>

    <div class="attachments-list">
        <div class="attachments-item">
            <a class="attachments-thumb" href="https://example.com/image1.jpg"></a>
        </div>
        <div class="attachments-item">
            <a class="attachments-thumb" href="https://example.com/image2.jpg"></a>
        </div>
        <div class="attachments-item">
            <a class="attachments-thumb" href="https://example.com/image3.jpg"></a>
        </div>
    </div>
</div>
"""


def test_extracts_offer_and_seller_information():
    detail = parse_offer_detail(OFFER_DETAIL_HTML)

    assert detail.offer_id == 29228318
    assert detail.seller_id == "9542931"
    assert detail.seller == "test_seller"
    assert detail.auto_delivery is True


def test_extracts_only_offer_characteristics():
    detail = parse_offer_detail(OFFER_DETAIL_HTML)

    assert detail.params == {
        "Arena": "1",
        "Level": "10",
        "Cups": "600",
        "Cards": "16",
        "Name change": "Yes",
        "Availability": "1 pc.",
    }

    assert "Balance deduction" not in detail.params
    assert "Discount" not in detail.params


def test_extracts_short_and_full_descriptions():
    detail = parse_offer_detail(OFFER_DETAIL_HTML)

    assert detail.short_description == "Short description text"
    assert detail.description == "Full description text"


def test_extracts_all_images():
    detail = parse_offer_detail(OFFER_DETAIL_HTML)

    assert detail.images == [
        "https://example.com/image1.jpg",
        "https://example.com/image2.jpg",
        "https://example.com/image3.jpg",
    ]


def test_empty_or_invalid_html_returns_empty_detail():
    for html in ("", "<html><body>Offer not found</body></html>"):
        detail = parse_offer_detail(html)

        assert detail.offer_id is None
        assert detail.seller_id is None
        assert detail.seller is None
        assert detail.auto_delivery is False
        assert detail.params == {}
        assert detail.short_description == ""
        assert detail.description == ""
        assert detail.images == []
