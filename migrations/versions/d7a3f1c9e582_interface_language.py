"""Interface language setting."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d7a3f1c9e582"
down_revision: Union[str, Sequence[str], None] = "c4e1a7b9d520"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("language", sa.String(length=5), nullable=True))


def downgrade() -> None:
    op.drop_column("app_settings", "language")
