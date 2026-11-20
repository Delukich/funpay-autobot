"""How many photos of the competitor's offer are moved to a copy."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d2a7b5c9e614"
down_revision: Union[str, Sequence[str], None] = "c1f6a4b8d513"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("copy_max_photos", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("app_settings", "copy_max_photos")
