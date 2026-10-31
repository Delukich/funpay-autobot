from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session, aliased

from app.db.models.category import (
    CATEGORY_KIND_CHIPS,
    CATEGORY_KIND_GAME,
    CATEGORY_KIND_LOTS,
    FunPayCategory,
)
from app.integrations.funpay.category_parser import parse_catalog
from app.integrations.funpay.client import FunPayClient


SUBCATEGORY_KINDS = (CATEGORY_KIND_LOTS, CATEGORY_KIND_CHIPS)

# Arbitrary constant key for the PostgreSQL advisory lock of the sync.
SYNC_LOCK_KEY = 0x46504341  # "FPCA"

# A catalog smaller than this share of the active one is treated as a
# broken page, not as mass removal of categories.
MIN_CATALOG_SHARE = 0.5


class CategorySyncError(Exception):
    def __init__(self, message: str, status_code: int):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


@dataclass(frozen=True)
class CategorySyncResult:
    games: int
    subcategories: int
    created: int
    updated: int
    deactivated: int


@dataclass(frozen=True)
class SubcategoryWithGame:
    subcategory: FunPayCategory
    game: FunPayCategory


def _acquire_sync_lock(db: Session) -> None:
    if db.get_bind().dialect.name != "postgresql":
        return

    acquired = db.execute(
        text("SELECT pg_try_advisory_xact_lock(:key)"),
        {"key": SYNC_LOCK_KEY},
    ).scalar()

    if not acquired:
        raise CategorySyncError(
            "Синхронізація категорій уже виконується.",
            409,
        )


def sync_funpay_categories(
    db: Session,
    client: FunPayClient,
) -> CategorySyncResult:
    """Synchronize games and subcategories from the FunPay homepage.

    Rows missing from the page are deactivated, not deleted, so drafts
    keep their references.
    """

    catalog = parse_catalog(client.get_homepage_html())

    if not catalog.games or not catalog.subcategories:
        raise CategorySyncError(
            "На головній сторінці FunPay не знайдено каталогу. "
            "Наявні записи не змінено.",
            502,
        )

    try:
        _acquire_sync_lock(db)

        existing = {
            (row.kind, row.funpay_id): row
            for row in db.scalars(select(FunPayCategory))
        }
        active_subcategories = sum(
            1
            for row in existing.values()
            if row.is_active and row.kind in SUBCATEGORY_KINDS
        )

        if len(catalog.subcategories) < active_subcategories * MIN_CATALOG_SHARE:
            raise CategorySyncError(
                f"FunPay повернув лише {len(catalog.subcategories)} "
                f"підкатегорій замість приблизно {active_subcategories}. "
                "Схоже на неповну сторінку, наявні записи не змінено.",
                502,
            )

        now = datetime.now(timezone.utc)
        seen: set[tuple[str, int]] = set()
        created = 0
        updated = 0

        def upsert(kind, funpay_id, **fields) -> FunPayCategory:
            nonlocal created, updated
            key = (kind, funpay_id)
            seen.add(key)
            row = existing.get(key)

            if row is None:
                row = FunPayCategory(kind=kind, funpay_id=funpay_id)
                db.add(row)
                existing[key] = row
                created += 1
            else:
                updated += 1

            for name, value in fields.items():
                setattr(row, name, value)
            row.is_active = True
            row.synced_at = now
            return row

        games: dict[int, FunPayCategory] = {}
        for item in catalog.games:
            games[item.funpay_id] = upsert(
                CATEGORY_KIND_GAME,
                item.funpay_id,
                parent_id=None,
                name=item.name,
                region=item.region,
                url=item.url,
            )

        # Games need primary keys before subcategories can reference them.
        db.flush()

        for item in catalog.subcategories:
            upsert(
                item.kind,
                item.funpay_id,
                parent_id=games[item.game_id].id,
                name=item.name,
                region=None,
                url=item.url,
            )

        deactivated = 0
        for key, row in existing.items():
            if key not in seen and row.is_active:
                row.is_active = False
                deactivated += 1

        db.commit()
    except Exception:
        db.rollback()
        raise

    return CategorySyncResult(
        games=len(catalog.games),
        subcategories=len(catalog.subcategories),
        created=created,
        updated=updated,
        deactivated=deactivated,
    )


def search_funpay_subcategories(
    db: Session,
    query: str | None = None,
    game_id: int | None = None,
    limit: int = 50,
) -> list[SubcategoryWithGame]:
    """Find active subcategories by their own or their game's name."""

    game = aliased(FunPayCategory)
    statement = (
        select(FunPayCategory, game)
        .join(game, FunPayCategory.parent_id == game.id)
        .where(
            FunPayCategory.kind.in_(SUBCATEGORY_KINDS),
            FunPayCategory.is_active.is_(True),
            game.is_active.is_(True),
        )
    )

    if game_id is not None:
        statement = statement.where(game.id == game_id)

    if query and query.strip():
        pattern = f"%{query.strip()}%"
        statement = statement.where(
            or_(
                FunPayCategory.name.ilike(pattern),
                game.name.ilike(pattern),
            )
        )

    statement = statement.order_by(
        game.name,
        game.region,
        FunPayCategory.name,
    ).limit(limit)

    return [
        SubcategoryWithGame(subcategory=subcategory, game=parent)
        for subcategory, parent in db.execute(statement).all()
    ]


def search_funpay_games(
    db: Session,
    query: str | None = None,
    limit: int = 50,
) -> list[FunPayCategory]:
    statement = select(FunPayCategory).where(
        FunPayCategory.kind == CATEGORY_KIND_GAME,
        FunPayCategory.is_active.is_(True),
    )

    if query and query.strip():
        statement = statement.where(
            FunPayCategory.name.ilike(f"%{query.strip()}%")
        )

    statement = statement.order_by(
        FunPayCategory.name,
        FunPayCategory.region,
    ).limit(limit)

    return list(db.scalars(statement).all())


def get_subcategory_with_game(
    db: Session,
    category_id: int,
) -> SubcategoryWithGame | None:
    subcategory = db.get(FunPayCategory, category_id)

    if (
        subcategory is None
        or subcategory.kind not in SUBCATEGORY_KINDS
        or subcategory.parent_id is None
    ):
        return None

    game = db.get(FunPayCategory, subcategory.parent_id)
    if game is None:
        return None

    return SubcategoryWithGame(subcategory=subcategory, game=game)


def require_active_subcategory(
    db: Session,
    category_id: int,
) -> SubcategoryWithGame:
    """Return an active subcategory or raise ValueError with a reason."""

    item = get_subcategory_with_game(db, category_id)

    if item is None:
        raise ValueError(
            "Категорію FunPay не знайдено або це гра, а не підкатегорія."
        )

    if not item.subcategory.is_active or not item.game.is_active:
        raise ValueError(
            "Категорія FunPay більше не доступна на FunPay. Обери іншу."
        )

    return item


@dataclass(frozen=True)
class CatalogStats:
    games: int
    subcategories: int
    inactive_subcategories: int
    synced_at: datetime | None


def get_catalog_stats(db: Session) -> CatalogStats:
    is_subcategory = FunPayCategory.kind.in_(SUBCATEGORY_KINDS)
    row = db.execute(
        select(
            func.count().filter(
                FunPayCategory.kind == CATEGORY_KIND_GAME,
                FunPayCategory.is_active.is_(True),
            ),
            func.count().filter(is_subcategory, FunPayCategory.is_active.is_(True)),
            func.count().filter(is_subcategory, FunPayCategory.is_active.is_(False)),
            func.max(FunPayCategory.synced_at),
        )
    ).one()

    return CatalogStats(
        games=row[0],
        subcategories=row[1],
        inactive_subcategories=row[2],
        synced_at=row[3],
    )
