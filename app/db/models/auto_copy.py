from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base

# Category state in the auto-copy campaign.
AUTO_COPY_ACTIVE = "active"        # copying continues
AUTO_COPY_DONE = "done"            # target number of copies reached
AUTO_COPY_LIMIT = "limit"          # FunPay refused more offers in the category
AUTO_COPY_EXHAUSTED = "exhausted"  # no more suitable competitor offers
AUTO_COPY_ERROR = "error"          # needs the user's attention


class AutoCopyCategory(Base):
    """A lots subcategory that the background auto-copy fills, in `position` order."""

    __tablename__ = "auto_copy_categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int] = mapped_column(
        ForeignKey("funpay_categories.id", ondelete="CASCADE"), unique=True
    )
    position: Mapped[int] = mapped_column(default=0)
    enabled: Mapped[bool] = mapped_column(default=True)
    # How many live bot copies to keep in the category; None = until FunPay's limit.
    target_count: Mapped[int | None] = mapped_column(nullable=True)
    # Own criteria of the category (OfferFilter fields as JSON);
    # None = the common auto-copy criteria (AppSettings.auto_copy_filters).
    filters: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    # Own order in which suitable offers are copied: strongest | cheapest | reviews;
    # None = the common order (AppSettings.auto_copy_sort).
    sort_by: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=AUTO_COPY_ACTIVE)
    # Competitor offers that cannot be copied (bad params, form mismatch...).
    skipped_offer_ids: Mapped[list[int] | None] = mapped_column(JSON, nullable=True)
    # Consecutive FunPay save refusals; two in a row are treated as the limit.
    save_failures: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
