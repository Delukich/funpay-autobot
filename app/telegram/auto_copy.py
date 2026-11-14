"""Auto-copy operations for the Telegram bot.

A thin adapter over the same functions the web panel calls (app/api/auto_copy.py),
so the queue rules (duplicates, lots-only categories, positions, re-opening a
finished category, preview order) live in one place. Every call opens its own
DB session and runs in a worker thread: database and FunPay work never blocks
the bot's event loop.
"""

import asyncio
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.api import auto_copy as api
from app.api.settings import get_or_create_settings
from app.core.errors import ServiceError
from app.db.models import AutoCopyCategory
from app.db.models.category import CATEGORY_KIND_LOTS
from app.db.session import SessionLocal
from app.services import publish_pacing
from app.services.app_settings import funpay_currency
from app.services.auto_copy import common_filter_data, entry_filter_data
from app.services.funpay_categories import (
    get_subcategory_with_game,
    search_funpay_games,
    search_funpay_subcategories,
)

GAMES_LIMIT = 10
SUBCATEGORIES_LIMIT = 60


class AutoCopyActionError(Exception):
    """A user-facing reason why an auto-copy action failed."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class GameOption:
    id: int
    name: str


@dataclass(frozen=True)
class SubcategoryOption:
    id: int
    name: str
    game: str
    queued: bool


DB_ERROR = "Помилка бази даних. Перевірте, чи запущений PostgreSQL, і спробуйте пізніше."


def _call(action, *args):
    try:
        db = SessionLocal()
    except SQLAlchemyError as exc:
        raise AutoCopyActionError(DB_ERROR) from exc
    try:
        return action(db, *args)
    except HTTPException as exc:
        db.rollback()
        raise AutoCopyActionError(str(exc.detail)) from exc
    except ServiceError as exc:
        db.rollback()
        raise AutoCopyActionError(exc.message) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise AutoCopyActionError(DB_ERROR) from exc
    finally:
        db.close()


async def _run(action, *args):
    return await asyncio.to_thread(_call, action, *args)


# --- queue state and changes (same functions as the web panel) -------------------

async def get_overview() -> api.AutoCopyRead:
    return await _run(lambda db: api.get_auto_copy(db))


async def set_enabled(enabled: bool) -> api.AutoCopyRead:
    return await _run(lambda db: api.set_enabled(api.EnabledUpdate(enabled=enabled), db))


def _update(entry_id: int, update: api.CategoryUpdate):
    return lambda db: api.update_category(entry_id, update, db)


async def set_category_enabled(entry_id: int, enabled: bool) -> api.AutoCopyRead:
    return await _run(_update(entry_id, api.CategoryUpdate(enabled=enabled)))


async def move_category(entry_id: int, direction: int) -> api.AutoCopyRead:
    return await _run(_update(entry_id, api.CategoryUpdate(move=direction)))


async def set_target(entry_id: int, target: int | None) -> api.AutoCopyRead:
    # Passing target_count explicitly (even None = until FunPay's limit) marks it as set.
    return await _run(_update(entry_id, api.CategoryUpdate(target_count=target)))


async def delete_category(entry_id: int) -> api.AutoCopyRead:
    return await _run(lambda db: api.delete_category(entry_id, db))


async def add_category(category_id: int, target: int | None) -> api.AutoCopyRead:
    create = api.CategoryCreate(category_id=category_id, target_count=target)
    return await _run(lambda db: api.add_category(create, db))


async def get_preview(entry_id: int, limit: int) -> tuple[api.PreviewRead, str | None]:
    """Competitor offers that would be copied next (reads FunPay)."""
    def action(db):
        return api.preview_category(entry_id, limit, db), funpay_currency(db)

    return await _run(action)


def find_category(overview: api.AutoCopyRead, entry_id: int):
    return next((item for item in overview.categories if item.id == entry_id), None)


# --- choosing a category to add (the synced FunPay catalog) ----------------------

async def find_games(query: str) -> list[GameOption]:
    def action(db):
        return [
            GameOption(game.id, f"{game.name} ({game.region})" if game.region else game.name)
            for game in search_funpay_games(db, query, limit=GAMES_LIMIT)
        ]

    return await _run(action)


async def lots_subcategories(game_id: int) -> list[SubcategoryOption]:
    """Lots subcategories of a game (auto-copy does not work with currency/chips)."""
    def action(db):
        queued = set(db.scalars(select(AutoCopyCategory.category_id)))
        items = search_funpay_subcategories(db, game_id=game_id, limit=SUBCATEGORIES_LIMIT)
        return [
            SubcategoryOption(item.subcategory.id, item.subcategory.name, item.game.name,
                              item.subcategory.id in queued)
            for item in items
            if item.subcategory.kind == CATEGORY_KIND_LOTS
        ]

    return await _run(action)


async def subcategory_option(category_id: int) -> SubcategoryOption | None:
    def action(db):
        item = get_subcategory_with_game(db, category_id)
        if item is None or item.subcategory.kind != CATEGORY_KIND_LOTS:
            return None
        queued = db.scalar(
            select(AutoCopyCategory.id).where(AutoCopyCategory.category_id == category_id)
        )
        return SubcategoryOption(item.subcategory.id, item.subcategory.name, item.game.name,
                                 queued is not None)

    return await _run(action)


# --- criteria, order and restart of one category ---------------------------------

# entry_id COMMON = the common criteria of every category without its own.
COMMON = 0


def _filters_update(entry_id: int, changes: dict):
    """Apply `changes` on top of the criteria in effect; the rest stay.

    For a category that follows the common criteria this gives it its own
    criteria (a copy of the common ones with the change).
    """
    def action(db):
        app_settings = get_or_create_settings(db)
        if entry_id == COMMON:
            current = common_filter_data(app_settings)
        else:
            current = entry_filter_data(api._get_entry(db, entry_id), app_settings)
        try:
            filters = api.OfferFilterRead(**{**current, **changes})
        except ValidationError as exc:
            raise AutoCopyActionError("Некоректне значення критерію.") from exc
        if entry_id == COMMON:
            return api.set_common_criteria(api.CommonCriteriaUpdate(filters=filters), db)
        return api.update_category(entry_id, api.CategoryUpdate(filters=filters), db)

    return action


async def update_filters(entry_id: int, changes: dict) -> api.AutoCopyRead:
    """Change some criteria. Low > high is refused like in the web panel."""
    return await _run(_filters_update(entry_id, changes))


async def reset_filters(entry_id: int) -> api.AutoCopyRead:
    """A category: drop its own criteria and order (follow the common ones).
    The common criteria: take the market page filter."""
    def action(db):
        if entry_id != COMMON:
            return api.update_category(entry_id, api.CategoryUpdate(use_common=True), db)
        market = api.OfferFilterRead(**(get_or_create_settings(db).market_filters or {}))
        return api.set_common_criteria(api.CommonCriteriaUpdate(filters=market), db)

    return await _run(action)


async def set_sort(entry_id: int, sort_by: str) -> api.AutoCopyRead:
    if entry_id == COMMON:
        return await _run(lambda db: api.set_common_criteria(api.CommonCriteriaUpdate(sort_by=sort_by), db))
    return await _run(_update(entry_id, api.CategoryUpdate(sort_by=sort_by)))


async def restart_category(entry_id: int) -> api.AutoCopyRead:
    """Resume a finished/paused category and forget skipped competitor offers."""
    return await _run(_update(entry_id, api.CategoryUpdate(restart=True)))


# --- copy price and pacing (shared by every way of publishing) ----------------------

async def set_price_multiplier(value) -> api.AutoCopyRead:
    def action(db):
        try:
            update = api.MultiplierUpdate(multiplier=value)
        except ValidationError as exc:
            raise AutoCopyActionError("Множник має бути від 0.5 до 5.") from exc
        return api.set_price_multiplier(update, db)

    return await _run(action)


PACING_FIELDS = ("min_delay_seconds", "max_delay_seconds", "daily_limit")


async def set_pacing_value(field: str, value) -> api.AutoCopyRead:
    """Change one of: pause from / pause to (seconds), offers per 24 hours."""
    if field not in PACING_FIELDS:
        raise AutoCopyActionError("Невідомий параметр паузи.")

    def action(db):
        current = publish_pacing.limits(db)
        values = {
            "min_delay_seconds": current.min_delay_seconds,
            "max_delay_seconds": current.max_delay_seconds,
            "daily_limit": current.daily_limit,
            field: value,
        }
        try:
            update = api.PacingUpdate(**values)
        except ValidationError as exc:
            raise AutoCopyActionError("Некоректне значення паузи або ліміту.") from exc
        return api.set_pacing(update, db)

    return await _run(action)


async def reset_pacing() -> api.AutoCopyRead:
    """Back to the .env defaults."""
    return await _run(lambda db: api.reset_pacing(db))
