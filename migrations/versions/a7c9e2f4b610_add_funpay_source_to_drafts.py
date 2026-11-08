"""Allow drafts from own FunPay offers without a linked product."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a7c9e2f4b610"
down_revision: Union[str, Sequence[str], None] = "d6a9b1c3e548"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "listing_drafts",
        "product_id",
        existing_type=sa.Integer(),
        nullable=True,
    )
    op.add_column(
        "listing_drafts",
        sa.Column("source_offer_id", sa.BigInteger(), nullable=True),
    )


def downgrade() -> None:
    # Downgrade requires all source-based drafts to be removed first.
    op.drop_column("listing_drafts", "source_offer_id")
    op.alter_column(
        "listing_drafts",
        "product_id",
        existing_type=sa.Integer(),
        nullable=False,
    )
