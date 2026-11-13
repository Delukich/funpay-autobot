
from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, JSON, DateTime, ForeignKey, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class ListingDraft(Base):
    __tablename__ = "listing_drafts"

    id: Mapped[int] = mapped_column(primary_key=True)

    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )

    source_offer_id: Mapped[int | None] = mapped_column(
        BigInteger(), nullable=True,
    )
    # Where source_offer_id points: "competitor" (copied lot) or "own" (my lot).
    source_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)

    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    title_en: Mapped[str | None] = mapped_column(String(200), nullable=True)
    description_en: Mapped[str | None] = mapped_column(Text, nullable=True)

    payment_msg: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_msg_en: Mapped[str | None] = mapped_column(Text, nullable=True)
    images: Mapped[str | None] = mapped_column(Text, nullable=True)

    amount: Mapped[int | None] = mapped_column(nullable=True)
    extra_fields: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    auto_delivery_items: Mapped[str | None] = mapped_column(Text, nullable=True)
    auto_delivery_enabled: Mapped[bool] = mapped_column(
        default=False,
        nullable=False,
    )

    price: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    funpay_subcategory_id: Mapped[int | None] = mapped_column(
        ForeignKey("funpay_categories.id", ondelete="SET NULL"),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(30), default="draft", index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
