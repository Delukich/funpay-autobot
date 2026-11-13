"""Persist own-offer IDs for safe reconciliation of source copies."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f8a2c6d0e431"
down_revision: Union[str, Sequence[str], None] = "650d72eee1d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "publications",
        sa.Column("source_offer_snapshot", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("publications", "source_offer_snapshot")
