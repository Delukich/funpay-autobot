import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import FunPayCategory
from app.db.session import Base
from app.services.funpay_categories import (
    CategorySyncError,
    get_subcategory_with_game,
    search_funpay_games,
    search_funpay_subcategories,
    sync_funpay_categories,
)
from tests.test_funpay_category_parser import (
    REGIONAL_GAME_BLOCK,
    SINGLE_GAME_BLOCK,
)


class FakeClient:
    def __init__(self, html):
        self.html = html

    def get_homepage_html(self):
        return self.html


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()

    yield session

    session.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def get_row(db, kind, funpay_id):
    return db.scalars(
        select(FunPayCategory).where(
            FunPayCategory.kind == kind,
            FunPayCategory.funpay_id == funpay_id,
        )
    ).one()


def test_sync_builds_hierarchy(db):
    result = sync_funpay_categories(
        db,
        FakeClient(SINGLE_GAME_BLOCK + REGIONAL_GAME_BLOCK),
    )

    assert result.games == 3
    assert result.subcategories == 7
    assert result.created == 10
    assert result.updated == 0
    assert result.deactivated == 0

    game = get_row(db, "game", 24)
    assert game.region == "EU, NA"
    assert game.parent_id is None

    lots = get_row(db, "lots", 6)
    chips = get_row(db, "chips", 6)
    assert lots.name == "Предметы"
    assert lots.parent_id == game.id
    assert chips.name == "Кинары"
    assert chips.parent_id == get_row(db, "game", 6).id


def test_repeated_sync_updates_without_duplicates(db):
    client = FakeClient(SINGLE_GAME_BLOCK + REGIONAL_GAME_BLOCK)
    sync_funpay_categories(db, client)
    first_id = get_row(db, "lots", 3486).id

    client.html = client.html.replace(">Донат<", ">Донат и подписки<")
    result = sync_funpay_categories(db, client)

    assert result.created == 0
    assert result.updated == 10
    assert len(db.scalars(select(FunPayCategory)).all()) == 10
    assert get_row(db, "lots", 3486).id == first_id
    assert get_row(db, "lots", 3487).name == "Донат и подписки"


def test_missing_categories_are_deactivated_and_restored(db):
    client = FakeClient(SINGLE_GAME_BLOCK + REGIONAL_GAME_BLOCK)
    sync_funpay_categories(db, client)

    client.html = SINGLE_GAME_BLOCK.replace(
        '<li><a href="https://funpay.com/lots/3490/">Прочее</a></li>',
        "",
    ) + REGIONAL_GAME_BLOCK
    result = sync_funpay_categories(db, client)

    assert result.deactivated == 1
    assert get_row(db, "lots", 3490).is_active is False

    client.html = SINGLE_GAME_BLOCK + REGIONAL_GAME_BLOCK
    sync_funpay_categories(db, client)

    assert get_row(db, "lots", 3490).is_active is True


def test_empty_page_does_not_change_catalog(db):
    sync_funpay_categories(db, FakeClient(SINGLE_GAME_BLOCK))

    with pytest.raises(CategorySyncError) as error:
        sync_funpay_categories(db, FakeClient("<html></html>"))

    assert error.value.status_code == 502
    assert all(row.is_active for row in db.scalars(select(FunPayCategory)))


def test_much_smaller_catalog_is_rejected(db):
    sync_funpay_categories(
        db,
        FakeClient(SINGLE_GAME_BLOCK + REGIONAL_GAME_BLOCK),
    )

    only_one = SINGLE_GAME_BLOCK.replace(
        '<li><a href="https://funpay.com/lots/3487/">Донат</a></li> '
        '<li><a href="https://funpay.com/lots/3490/">Прочее</a></li>',
        "",
    )

    with pytest.raises(CategorySyncError):
        sync_funpay_categories(db, FakeClient(only_one))

    assert all(row.is_active for row in db.scalars(select(FunPayCategory)))


def test_search_matches_game_or_subcategory_name(db):
    sync_funpay_categories(
        db,
        FakeClient(SINGLE_GAME_BLOCK + REGIONAL_GAME_BLOCK),
    )

    by_game = search_funpay_subcategories(db, query="abyss")
    assert {item.subcategory.name for item in by_game} == {
        "Аккаунты",
        "Донат",
        "Прочее",
    }

    by_name = search_funpay_subcategories(db, query="Предметы")
    assert len(by_name) == 1
    assert by_name[0].game.region == "EU, NA"

    game_id = get_row(db, "game", 6).id
    in_game = search_funpay_subcategories(db, game_id=game_id)
    assert {item.subcategory.funpay_id for item in in_game} == {6, 24}

    assert [game.region for game in search_funpay_games(db, query="aion")] == [
        "EU, NA",
        "RU",
    ]


def test_get_subcategory_rejects_games(db):
    sync_funpay_categories(db, FakeClient(SINGLE_GAME_BLOCK))

    assert get_subcategory_with_game(db, get_row(db, "game", 754).id) is None

    item = get_subcategory_with_game(db, get_row(db, "lots", 3487).id)
    assert item.game.name == "Abyss of Dungeons"
