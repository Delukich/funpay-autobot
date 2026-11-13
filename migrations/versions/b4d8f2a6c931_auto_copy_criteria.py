"""Per-category selection criteria and order for auto-copy."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b4d8f2a6c931"
down_revision: Union[str, Sequence[str], None] = "a7c3e9b1d520"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auto_copy_categories", sa.Column("filters", sa.JSON(), nullable=True))
    op.add_column(
        "auto_copy_categories",
        sa.Column("sort_by", sa.String(20), nullable=False, server_default="strongest"),
    )


def downgrade() -> None:
    op.drop_column("auto_copy_categories", "sort_by")
    op.drop_column("auto_copy_categories", "filters")
