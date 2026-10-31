
"""Rebuild FunPay categories as a game -> subcategory hierarchy.

The previous table used the FunPay ID as primary key, although lots and
chips have separate ID sequences, and stored game names under
subcategory IDs. Its rows cannot be converted reliably, so the table is
recreated empty and must be filled by a new synchronization.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b7e1c3d5f920"
down_revision: Union[str, Sequence[str], None] = "2ae7dda0fc35"
branch_labels = None
depends_on = None


DRAFT_FK = "fk_listing_drafts_funpay_subcategory_id"


def upgrade() -> None:
    op.drop_constraint(DRAFT_FK, "listing_drafts", type_="foreignkey")
    # Old references point to unreliable IDs.
    op.execute("UPDATE listing_drafts SET funpay_subcategory_id = NULL")

    op.drop_index("ix_funpay_categories_is_active", table_name="funpay_categories")
    op.drop_index("ix_funpay_categories_parent_id", table_name="funpay_categories")
    op.drop_table("funpay_categories")

    op.create_table(
        "funpay_categories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("funpay_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column(
            "parent_id",
            sa.Integer(),
            sa.ForeignKey("funpay_categories.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("region", sa.String(length=100), nullable=True),
        sa.Column("url", sa.String(length=500), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "kind",
            "funpay_id",
            name="uq_funpay_categories_kind_funpay_id",
        ),
    )
    op.create_index(
        "ix_funpay_categories_parent_id",
        "funpay_categories",
        ["parent_id"],
    )
    op.create_index(
        "ix_funpay_categories_is_active",
        "funpay_categories",
        ["is_active"],
    )

    op.create_foreign_key(
        DRAFT_FK,
        "listing_drafts",
        "funpay_categories",
        ["funpay_subcategory_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(DRAFT_FK, "listing_drafts", type_="foreignkey")
    op.execute("UPDATE listing_drafts SET funpay_subcategory_id = NULL")

    op.drop_index("ix_funpay_categories_is_active", table_name="funpay_categories")
    op.drop_index("ix_funpay_categories_parent_id", table_name="funpay_categories")
    op.drop_table("funpay_categories")

    op.create_table(
        "funpay_categories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "parent_id",
            sa.Integer(),
            sa.ForeignKey("funpay_categories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=True),
        sa.Column("kind", sa.String(length=30), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_funpay_categories_parent_id",
        "funpay_categories",
        ["parent_id"],
    )
    op.create_index(
        "ix_funpay_categories_is_active",
        "funpay_categories",
        ["is_active"],
    )

    op.create_foreign_key(
        DRAFT_FK,
        "listing_drafts",
        "funpay_categories",
        ["funpay_subcategory_id"],
        ["id"],
        ondelete="SET NULL",
    )
