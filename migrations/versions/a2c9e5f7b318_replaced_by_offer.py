"""Remember which new offer replaced a copy whose original disappeared."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a2c9e5f7b318"
down_revision: Union[str, Sequence[str], None] = "f1b8d4c7a296"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("publications", sa.Column("replaced_by_offer_id", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("publications", "replaced_by_offer_id")
