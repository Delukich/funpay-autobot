"""Common auto-copy criteria and order for all categories.

Categories whose criteria are just the market page default (what they were
copied from when added) and whose order is the default start following the
common settings; categories with their own criteria keep them.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c4e1a7b9d520"
down_revision: Union[str, Sequence[str], None] = "b3d0f6a8c419"
branch_labels = None
depends_on = None


def _meaningful(filters: dict | None) -> dict:
    """Criteria without the "no limit" values (None, False, empty text)."""
    return {key: value for key, value in (filters or {}).items() if value not in (None, False, "")}


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("auto_copy_filters", sa.JSON(), nullable=True))
    op.add_column("app_settings", sa.Column("auto_copy_sort", sa.String(length=20), nullable=True))
    with op.batch_alter_table("auto_copy_categories") as batch:
        batch.alter_column("sort_by", existing_type=sa.String(length=20), nullable=True, server_default=None)

    bind = op.get_bind()
    settings = sa.table("app_settings", sa.column("id"), sa.column("market_filters", sa.JSON()))
    categories = sa.table(
        "auto_copy_categories",
        sa.column("id"), sa.column("filters", sa.JSON(none_as_null=True)), sa.column("sort_by", sa.String()),
    )
    market = bind.execute(sa.select(settings.c.market_filters).where(settings.c.id == 1)).scalar()
    default = _meaningful(market)
    for row in bind.execute(sa.select(categories.c.id, categories.c.filters, categories.c.sort_by)).all():
        changes = {}
        if row.filters is not None and _meaningful(row.filters) == default:
            changes["filters"] = None
        if row.sort_by == "strongest":
            changes["sort_by"] = None
        if changes:
            bind.execute(categories.update().where(categories.c.id == row.id).values(**changes))


def downgrade() -> None:
    bind = op.get_bind()
    categories = sa.table("auto_copy_categories", sa.column("sort_by", sa.String()))
    bind.execute(categories.update().where(categories.c.sort_by.is_(None)).values(sort_by="strongest"))
    with op.batch_alter_table("auto_copy_categories") as batch:
        batch.alter_column("sort_by", existing_type=sa.String(length=20), nullable=False,
                           server_default="strongest")
    op.drop_column("app_settings", "auto_copy_sort")
    op.drop_column("app_settings", "auto_copy_filters")
