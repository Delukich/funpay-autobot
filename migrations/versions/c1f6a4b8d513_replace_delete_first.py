"""Replacement order: delete the old lot first, and pending replacements."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c1f6a4b8d513"
down_revision: Union[str, Sequence[str], None] = "b9e5f3a7c402"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("replace_delete_first", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("publications", sa.Column("replacement_pending", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("publications", "replacement_pending")
    op.drop_column("app_settings", "replace_delete_first")
