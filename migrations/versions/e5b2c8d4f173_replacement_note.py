"""Why the last replacement of a copy did not finish."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e5b2c8d4f173"
down_revision: Union[str, Sequence[str], None] = "d7a3f1c9e582"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("publications", sa.Column("replacement_note", sa.Text(), nullable=True))
    op.add_column(
        "publications", sa.Column("replacement_note_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("publications", "replacement_note_at")
    op.drop_column("publications", "replacement_note")
