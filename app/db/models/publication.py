from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, JSON, Numeric, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


# "manual" waits for the user to place the offer and confirm its ID.
PUBLICATION_ACTIVE_STATUSES = ("pending", "processing", "manual")

PUBLICATION_MODE_AUTO = "auto"
PUBLICATION_MODE_MANUAL = "manual"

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
            postgresql_where=text("status IN ('pending', 'processing', 'manual')"),
            sqlite_where=text("status IN ('pending', 'processing', 'manual')"),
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
    # "auto": the worker publishes; "manual": the user places the offer.
    mode: Mapped[str] = mapped_column(
        String(10), default=PUBLICATION_MODE_AUTO, server_default=PUBLICATION_MODE_AUTO
    )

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
    # Watching the competitor offer this copy was made from (see
    # app/services/original_watch.py): alive | suspect (missing once) | gone.
    original_state: Mapped[str | None] = mapped_column(String(10), nullable=True)
    original_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    original_next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Consecutive checks in which FunPay answered "offer not found".
    original_gone_checks: Mapped[int] = mapped_column(default=0, server_default="0")
    # Set when this offer was deleted because its original disappeared.
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The new offer published in its place (recorded before the old one is
    # deleted, so a retry never publishes a second replacement).
    replaced_by_offer_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Why the last replacement attempt did not finish (cleared once it does).
    # The old offer is already deleted ("delete first" order) and its
    # replacement is still to be published; retried until it succeeds.
    replacement_pending: Mapped[bool] = mapped_column(default=False, server_default="false")
    replacement_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    replacement_note_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Own offer IDs present before an uncertain competitor-copy save attempt.
    source_offer_snapshot: Mapped[list[int] | None] = mapped_column(JSON, nullable=True)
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
