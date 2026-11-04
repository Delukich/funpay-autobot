
"""Add seller's FunPay orders (sales) seen by the monitor."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d6a9b1c3e548"
down_revision: Union[str, Sequence[str], None] = "c5f8a0b2d437"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "funpay_orders",
        sa.Column("order_id", sa.String(length=30), primary_key=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("category", sa.String(length=255), nullable=False),
        sa.Column("buyer", sa.String(length=100), nullable=False),
        sa.Column("price", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("currency", sa.String(length=10), nullable=True),
        sa.Column("sale_date", sa.Date(), nullable=True),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_funpay_orders_status", "funpay_orders", ["status"])
    op.create_index("ix_funpay_orders_sale_date", "funpay_orders", ["sale_date"])


def downgrade() -> None:
    op.drop_index("ix_funpay_orders_sale_date", table_name="funpay_orders")
    op.drop_index("ix_funpay_orders_status", table_name="funpay_orders")
    op.drop_table("funpay_orders")
