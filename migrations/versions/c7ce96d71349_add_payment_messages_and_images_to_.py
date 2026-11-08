
"""add payment messages and images to drafts

Revision ID: c7ce96d71349
Revises: a7c9e2f4b610
Create Date: 2026-11-07 23:56:10.971653
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c7ce96d71349"
down_revision: Union[str, Sequence[str], None] = "a7c9e2f4b610"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "listing_drafts",
        sa.Column("payment_msg", sa.Text(), nullable=True),
    )
    op.add_column(
        "listing_drafts",
        sa.Column("payment_msg_en", sa.Text(), nullable=True),
    )
    op.add_column(
        "listing_drafts",
        sa.Column("images", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("listing_drafts", "images")
    op.drop_column("listing_drafts", "payment_msg_en")
    op.drop_column("listing_drafts", "payment_msg")
