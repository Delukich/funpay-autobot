
"""Add listing templates and auto-delivery goods to drafts."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a3d6e8f0b215"
down_revision: Union[str, Sequence[str], None] = "f2c5d7e9a104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "listing_templates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=100), nullable=False, unique=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("title_en", sa.String(length=200), nullable=True),
        sa.Column("description_en", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.add_column(
        "listing_drafts",
        sa.Column("auto_delivery_items", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("listing_drafts", "auto_delivery_items")
    op.drop_table("listing_templates")
