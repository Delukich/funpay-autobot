
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a2c4e6f8b102"
down_revision: Union[str, Sequence[str], None] = "1d8f5fd6ac2f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "commission_percent",
            sa.Numeric(5, 2),
            nullable=False,
            server_default=sa.text("0.00"),
        ),
    )

    # Початкове налаштування: комісія 0%.
    op.execute(
        sa.text(
            "INSERT INTO app_settings (id, commission_percent) "
            "VALUES (1, 0.00)"
        )
    )


def downgrade() -> None:
    op.drop_table("app_settings")
