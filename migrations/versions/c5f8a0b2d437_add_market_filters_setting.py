
"""Add saved default market filter to app settings."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c5f8a0b2d437"
down_revision: Union[str, Sequence[str], None] = "b4e7f9a1c326"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("market_filters", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("app_settings", "market_filters")
