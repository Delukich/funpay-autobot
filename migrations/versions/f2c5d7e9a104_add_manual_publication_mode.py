
"""Add manual publication mode."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2c5d7e9a104"
down_revision: Union[str, Sequence[str], None] = "e1b4c6d8f203"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "publications",
        sa.Column("mode", sa.String(length=10), nullable=False, server_default="auto"),
    )
    # Manual tasks also count as open: one per draft.
    op.drop_index("uq_publications_draft_active", table_name="publications")
    op.create_index(
        "uq_publications_draft_active",
        "publications",
        ["draft_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'processing', 'manual')"),
    )


def downgrade() -> None:
    op.execute("UPDATE publications SET status = 'cancelled' WHERE status = 'manual'")
    op.drop_index("uq_publications_draft_active", table_name="publications")
    op.create_index(
        "uq_publications_draft_active",
        "publications",
        ["draft_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'processing')"),
    )
    op.drop_column("publications", "mode")
