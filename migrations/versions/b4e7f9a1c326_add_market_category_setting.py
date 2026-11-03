
"""Add default market analysis category to app settings."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b4e7f9a1c326"
down_revision: Union[str, Sequence[str], None] = "a3d6e8f0b215"
branch_labels = None
depends_on = None

FK = "fk_app_settings_market_category_id"


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column("market_category_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        FK,
        "app_settings",
        "funpay_categories",
        ["market_category_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(FK, "app_settings", type_="foreignkey")
    op.drop_column("app_settings", "market_category_id")
