"""Anti-spam pause range and daily limit editable in the UI."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e7a3c1f5b964"
down_revision: Union[str, Sequence[str], None] = "d6f2b0e4a853"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("publish_min_delay_seconds", sa.Float(), nullable=True))
    op.add_column("app_settings", sa.Column("publish_max_delay_seconds", sa.Float(), nullable=True))
    op.add_column("app_settings", sa.Column("publish_daily_limit", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("app_settings", "publish_daily_limit")
    op.drop_column("app_settings", "publish_max_delay_seconds")
    op.drop_column("app_settings", "publish_min_delay_seconds")
