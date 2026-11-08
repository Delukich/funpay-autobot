"""add auto delivery enabled to drafts

Revision ID: 650d72eee1d0
Revises: c7ce96d71349
Create Date: 2026-11-08 00:12:59.398988

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "650d72eee1d0"
down_revision: Union[str, Sequence[str], None] = "c7ce96d71349"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "listing_drafts",
        sa.Column(
            "auto_delivery_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("listing_drafts", "auto_delivery_enabled")