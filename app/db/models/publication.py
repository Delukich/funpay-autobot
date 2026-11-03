from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Numeric, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


PUBLICATION_ACTIVE_STATUSES = ("pending", "processing")

# State of the linked FunPay offer as last seen on FunPay.
OFFER_STATE_ACTIVE = "active"
OFFER_STATE_INACTIVE = "inactive"
OFFER_STATE_MISSING = "missing"  # not among own offers any more
OFFER_STATE_DELETED = "deleted"  # deleted from this application


class Publication(Base):
    __tablename__ = "publications"
    __table_args__ = (
        # At most one queued or running task per draft.
        Index(
            "uq_publications_draft_active",
            "draft_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'processing')"),
            sqlite_where=text("status IN ('pending', 'processing')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    draft_id: Mapped[int] = mapped_column(
        ForeignKey("listing_drafts.id", ondelete="RESTRICT"),
        index=True,
    )

    status: Mapped[str] = mapped_column(
        String(30), default="pending", index=True
    )
    # Publish the offer as active (visible to buyers) or inactive.
    make_active: Mapped[bool] = mapped_column(default=True)

    scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    funpay_offer_id: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, index=True
    )
    funpay_node_id: Mapped[int | None] = mapped_column(nullable=True)
    offer_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    offer_price: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    offer_amount: Mapped[str | None] = mapped_column(String(30), nullable=True)
    offer_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    external_url: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    error_message: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
