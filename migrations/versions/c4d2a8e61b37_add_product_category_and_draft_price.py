
"""Add default FunPay subcategory to products and price to drafts."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c4d2a8e61b37"
down_revision: Union[str, Sequence[str], None] = "b7e1c3d5f920"
branch_labels = None
depends_on = None


PRODUCT_FK = "fk_products_funpay_subcategory_id"


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column("funpay_subcategory_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        PRODUCT_FK,
        "products",
        "funpay_categories",
        ["funpay_subcategory_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column(
        "listing_drafts",
        sa.Column("price", sa.Numeric(precision=12, scale=2), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("listing_drafts", "price")
    op.drop_constraint(PRODUCT_FK, "products", type_="foreignkey")
    op.drop_column("products", "funpay_subcategory_id")
