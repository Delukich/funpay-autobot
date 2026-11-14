"""Price multiplier for copies of competitor offers."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b3d0f6a8c419"
down_revision: Union[str, Sequence[str], None] = "a2c9e5f7b318"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("copy_price_multiplier", sa.Numeric(6, 3), nullable=True))


def downgrade() -> None:
    op.drop_column("app_settings", "copy_price_multiplier")
