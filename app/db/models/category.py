
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


CATEGORY_KIND_GAME = "game"
CATEGORY_KIND_LOTS = "lots"
CATEGORY_KIND_CHIPS = "chips"


class FunPayCategory(Base):
    """Game or subcategory of the FunPay catalog.

    `kind` is "game" for games and "lots"/"chips" for subcategories.
    FunPay uses separate ID sequences per kind, so `funpay_id` is unique
    only together with `kind`. Subcategories reference their game via
    `parent_id`.
    """

    __tablename__ = "funpay_categories"
    __table_args__ = (
        UniqueConstraint(
            "kind",
            "funpay_id",
            name="uq_funpay_categories_kind_funpay_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    funpay_id: Mapped[int] = mapped_column()
    kind: Mapped[str] = mapped_column(String(30))
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("funpay_categories.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    name: Mapped[str] = mapped_column(String(255))
    region: Mapped[str | None] = mapped_column(String(100), nullable=True)
    url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    is_active: Mapped[bool] = mapped_column(default=True, index=True)
    synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
