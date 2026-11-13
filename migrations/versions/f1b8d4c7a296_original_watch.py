"""Watch the originals of copied lots and replace copies whose original is gone."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1b8d4c7a296"
down_revision: Union[str, Sequence[str], None] = "e7a3c1f5b964"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("publications", sa.Column("original_state", sa.String(10), nullable=True))
    op.add_column("publications", sa.Column("original_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("publications", sa.Column("original_next_check_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("publications", sa.Column("original_gone_checks", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("publications", sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("app_settings", sa.Column("original_watch_mode", sa.String(10), nullable=False, server_default="off"))


def downgrade() -> None:
    op.drop_column("app_settings", "original_watch_mode")
    op.drop_column("publications", "replaced_at")
    op.drop_column("publications", "original_gone_checks")
    op.drop_column("publications", "original_next_check_at")
    op.drop_column("publications", "original_checked_at")
    op.drop_column("publications", "original_state")
