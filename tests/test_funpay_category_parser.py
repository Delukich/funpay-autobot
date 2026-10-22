from app.integrations.funpay.category_parser import parse_categories


def test_parse_categories_from_promo_game_items():
    html = """
    <div class="promo-game-item">
        <a href="/lots/123/">
            <span>Counter-Strike 2</span>
        </a>
    </div>
    <div class="promo-game-item">
        <a href="/chips/456/">Gold Coins</a>
    </div>
    <div class="other-item">
        <a href="/lots/789/">Should not appear</a>
    </div>
    """

    categories = parse_categories(html)

    assert len(categories) == 2
    assert categories[0].id == 123
    assert categories[0].name == "Counter-Strike 2"
    assert categories[0].kind == "lots"
    assert categories[0].url == "https://funpay.com/lots/123/"

    assert categories[1].id == 456
    assert categories[1].name == "Gold Coins"
    assert categories[1].kind == "chips"


def test_parse_categories_removes_duplicate_ids():
    html = """
    <div class="promo-game-item">
        <a href="/lots/123/">First name</a>
    </div>
    <div class="promo-game-item">
        <a href="/lots/123/">Duplicate name</a>
    </div>
    """

    categories = parse_categories(html)

    assert len(categories) == 1
    assert categories[0].name == "First name"


def test_parse_categories_ignores_invalid_links():
    html = """
    <div class="promo-game-item">
        <a href="/profile/">Profile</a>
        <a href="/lots/not-a-number/">Invalid</a>
        <a href="/lots/321/"></a>
    </div>
    """

    assert parse_categories(html) == []
