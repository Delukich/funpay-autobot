"""Switches for the original-watch Telegram messages (on by default)."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f6c3d9e5a284"
down_revision: Union[str, Sequence[str], None] = "e5b2c8d4f173"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("notify_original_gone", "notify_replaced"):
        op.add_column(
            "app_settings",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.true()),
        )


def downgrade() -> None:
    op.drop_column("app_settings", "notify_replaced")
    op.drop_column("app_settings", "notify_original_gone")
