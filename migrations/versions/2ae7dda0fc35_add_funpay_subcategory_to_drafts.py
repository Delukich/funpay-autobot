
"""Add FunPay categories and category reference to drafts."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "2ae7dda0fc35"
down_revision: Union[str, Sequence[str], None] = "a2c4e6f8b102"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "funpay_categories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "parent_id",
            sa.Integer(),
            sa.ForeignKey(
                "funpay_categories.id",
                ondelete="SET NULL",
            ),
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

    op.add_column(
        "listing_drafts",
        sa.Column("funpay_subcategory_id", sa.Integer(), nullable=True),
    )

    op.create_foreign_key(
        "fk_listing_drafts_funpay_subcategory_id",
        "listing_drafts",
        "funpay_categories",
        ["funpay_subcategory_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_listing_drafts_funpay_subcategory_id",
        "listing_drafts",
        type_="foreignkey",
    )
    op.drop_column("listing_drafts", "funpay_subcategory_id")

    op.drop_index(
        "ix_funpay_categories_is_active",
        table_name="funpay_categories",
    )
    op.drop_index(
        "ix_funpay_categories_parent_id",
        table_name="funpay_categories",
    )
    op.drop_table("funpay_categories")
