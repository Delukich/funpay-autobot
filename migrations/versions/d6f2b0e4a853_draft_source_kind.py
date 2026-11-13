"""Mark whether a draft's source offer is a competitor's or the user's own."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d6f2b0e4a853"
down_revision: Union[str, Sequence[str], None] = "c5e1a9d3f742"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("listing_drafts", sa.Column("source_kind", sa.String(12), nullable=True))
    # Drafts with a source offer and no product were created by competitor copying.
    op.execute(
        "UPDATE listing_drafts SET source_kind = 'competitor' "
        "WHERE source_offer_id IS NOT NULL AND product_id IS NULL"
    )


def downgrade() -> None:
    op.drop_column("listing_drafts", "source_kind")
