
"""Track node, state, price and amount of linked FunPay offers."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e1b4c6d8f203"
down_revision: Union[str, Sequence[str], None] = "d9a3f7b2c514"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("publications", sa.Column("funpay_node_id", sa.Integer(), nullable=True))
    op.add_column("publications", sa.Column("offer_state", sa.String(length=20), nullable=True))
    op.add_column(
        "publications",
        sa.Column("offer_price", sa.Numeric(precision=12, scale=2), nullable=True),
    )
    op.add_column("publications", sa.Column("offer_amount", sa.String(length=30), nullable=True))
    op.add_column(
        "publications",
        sa.Column("offer_checked_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Fill the node for offers published before this migration.
    op.execute(
        """
        UPDATE publications AS p
        SET funpay_node_id = c.funpay_id
        FROM listing_drafts AS d
        JOIN funpay_categories AS c ON c.id = d.funpay_subcategory_id
        WHERE d.id = p.draft_id AND p.funpay_offer_id IS NOT NULL
        """
    )


def downgrade() -> None:
    for column in (
        "offer_checked_at",
        "offer_amount",
        "offer_price",
        "offer_state",
        "funpay_node_id",
    ):
        op.drop_column("publications", column)
