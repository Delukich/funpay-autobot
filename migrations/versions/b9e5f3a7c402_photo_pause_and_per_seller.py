"""Photo upload pause and per-seller limit chosen in the UI."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b9e5f3a7c402"
down_revision: Union[str, Sequence[str], None] = "a8d4e2f6b391"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_settings", sa.Column("photo_upload_pause_seconds", sa.Float(), nullable=True))
    op.add_column("app_settings", sa.Column("copy_max_per_seller", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("app_settings", "copy_max_per_seller")
    op.drop_column("app_settings", "photo_upload_pause_seconds")
