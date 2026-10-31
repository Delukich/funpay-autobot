
"""Add FunPay offer fields to drafts and retry/offer tracking to publications."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9a3f7b2c514"
down_revision: Union[str, Sequence[str], None] = "c4d2a8e61b37"
branch_labels = None
depends_on = None


ACTIVE_STATUSES = sa.text("status IN ('pending', 'processing')")


def upgrade() -> None:
    op.add_column(
        "listing_drafts",
        sa.Column("title_en", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "listing_drafts",
        sa.Column("description_en", sa.Text(), nullable=True),
    )
    op.add_column(
        "listing_drafts",
        sa.Column("amount", sa.Integer(), nullable=True),
    )
    op.add_column(
        "listing_drafts",
        sa.Column("extra_fields", sa.JSON(), nullable=True),
    )

    op.add_column(
        "publications",
        sa.Column(
            "make_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.add_column(
        "publications",
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "publications",
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "publications",
        sa.Column("funpay_offer_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "publications",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_publications_funpay_offer_id",
        "publications",
        ["funpay_offer_id"],
    )
    op.create_index(
        "uq_publications_draft_active",
        "publications",
        ["draft_id"],
        unique=True,
        postgresql_where=ACTIVE_STATUSES,
    )


def downgrade() -> None:
    op.drop_index("uq_publications_draft_active", table_name="publications")
    op.drop_index("ix_publications_funpay_offer_id", table_name="publications")
    for column in (
        "updated_at",
        "funpay_offer_id",
        "next_attempt_at",
        "attempts",
        "make_active",
    ):
        op.drop_column("publications", column)

    for column in ("extra_fields", "amount", "description_en", "title_en"):
        op.drop_column("listing_drafts", column)
