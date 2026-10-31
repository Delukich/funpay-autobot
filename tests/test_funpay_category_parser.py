from app.integrations.funpay.category_parser import parse_catalog


# Markup copied from https://funpay.com/ (shortened to two blocks).
SINGLE_GAME_BLOCK = """
<div class="col-md-3 col-xs-6">
    <div class="promo-game-item">
        <div class="game-title" data-id="754"><a href="https://funpay.com/lots/3486/">Abyss of Dungeons</a></div>
        <ul class="list-inline" data-id="754"><li><a href="https://funpay.com/lots/3486/">Аккаунты</a></li> <li><a href="https://funpay.com/lots/3487/">Донат</a></li> <li><a href="https://funpay.com/lots/3490/">Прочее</a></li> </ul>
    </div>
</div>
"""

REGIONAL_GAME_BLOCK = """
<div class="col-md-3 col-xs-6">
    <div class="promo-game-item">
        <div class="game-title" data-id="6"><a href="https://funpay.com/chips/6/">Aion</a></div> <div class="game-title hidden" data-id="24"><a href="https://funpay.com/chips/26/">Aion</a></div>
        <div class="btn-group btn-group-xs" role="group">
            <button type="button" class="btn btn-primary" data-id="6">RU</button> <button type="button" class="btn btn-gray" data-id="24">EU, NA</button>
        </div>
        <ul class="list-inline" data-id="6"><li><a href="https://funpay.com/chips/6/">Кинары</a></li> <li><a href="https://funpay.com/lots/24/">Аккаунты</a></li> </ul>
        <ul class="list-inline hidden" data-id="24"><li><a href="https://funpay.com/chips/26/">Кинары</a></li> <li><a href="https://funpay.com/lots/6/">Предметы</a></li> </ul>
    </div>
</div>
"""


def test_subcategory_names_come_from_list_not_game_title():
    catalog = parse_catalog(SINGLE_GAME_BLOCK)

    assert len(catalog.games) == 1
    game = catalog.games[0]
    assert game.funpay_id == 754
    assert game.name == "Abyss of Dungeons"
    assert game.region is None

    names = {item.funpay_id: item.name for item in catalog.subcategories}
    assert names == {3486: "Аккаунты", 3487: "Донат", 3490: "Прочее"}
    assert all(item.game_id == 754 for item in catalog.subcategories)
    assert catalog.subcategories[0].url == "https://funpay.com/lots/3486/"


def test_regional_variants_are_separate_games():
    catalog = parse_catalog(REGIONAL_GAME_BLOCK)

    regions = {game.funpay_id: game.region for game in catalog.games}
    assert regions == {6: "RU", 24: "EU, NA"}

    by_game = {}
    for item in catalog.subcategories:
        by_game.setdefault(item.game_id, set()).add((item.kind, item.funpay_id))

    assert by_game == {
        6: {("chips", 6), ("lots", 24)},
        24: {("chips", 26), ("lots", 6)},
    }


def test_lots_and_chips_with_same_id_are_kept_apart():
    catalog = parse_catalog(REGIONAL_GAME_BLOCK)

    keys = {(item.kind, item.funpay_id) for item in catalog.subcategories}
    assert ("chips", 6) in keys
    assert ("lots", 6) in keys


def test_ignores_links_outside_promo_blocks_and_invalid_links():
    html = """
    <div class="other-item">
        <ul class="list-inline" data-id="1"><li><a href="/lots/789/">Outside</a></li></ul>
    </div>
    <div class="promo-game-item">
        <div class="game-title" data-id="5"><a href="/lots/1/">Game</a></div>
        <ul class="list-inline" data-id="5">
            <li><a href="/profile/">Profile</a></li>
            <li><a href="/lots/not-a-number/">Invalid</a></li>
            <li><a href="/lots/321/"></a></li>
            <li><a href="/en/lots/10/">Valid</a></li>
        </ul>
    </div>
    """

    catalog = parse_catalog(html)

    assert [game.funpay_id for game in catalog.games] == [5]
    assert [
        (item.kind, item.funpay_id, item.name)
        for item in catalog.subcategories
    ] == [("lots", 10, "Valid")]


def test_page_without_catalog_is_empty():
    catalog = parse_catalog("<html><body><p>Maintenance</p></body></html>")

    assert catalog.games == []
    assert catalog.subcategories == []
