"""Option: publish a copy without photos when they cannot be moved."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a8d4e2f6b391"
down_revision: Union[str, Sequence[str], None] = "f6c3d9e5a284"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "app_settings",
        sa.Column("copy_without_photos_on_failure", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("app_settings", "copy_without_photos_on_failure")
