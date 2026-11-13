"""Remember the FunPay account currency for showing draft prices."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c5e1a9d3f742"
down_revision: Union[str, Sequence[str], None] = "b4d8f2a6c931"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("funpay_currency", sa.String(10), nullable=True))


def downgrade() -> None:
    op.drop_column("app_settings", "funpay_currency")
