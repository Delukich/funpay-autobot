
from decimal import Decimal

from sqlalchemy import JSON, ForeignKey, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class AppSettings(Base):
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    commission_percent: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    # FunPay subcategory analysed on the market page by default.
    market_category_id: Mapped[int | None] = mapped_column(
        ForeignKey("funpay_categories.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Default filter of the market page (see OfferFilter).
    market_filters: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Auto-copy criteria shared by every category without its own (OfferFilter JSON);
    # None = the market page filter. Order of choice: strongest | cheapest | reviews.
    auto_copy_filters: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    auto_copy_sort: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Background copying of competitor offers into the chosen categories.
    auto_copy_enabled: Mapped[bool] = mapped_column(default=False, server_default="false")
    # FunPay account currency as last seen on FunPay (prices of offers use it).
    funpay_currency: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Anti-spam pacing chosen in the UI; None = the .env default.
    publish_min_delay_seconds: Mapped[float | None] = mapped_column(nullable=True)
    publish_max_delay_seconds: Mapped[float | None] = mapped_column(nullable=True)
    publish_daily_limit: Mapped[int | None] = mapped_column(nullable=True)
    # What to do when the original of a copied lot disappears: off | notify | replace.
    original_watch_mode: Mapped[str] = mapped_column(String(10), default="off", server_default="off")
    # Telegram messages of the original watch; both are on unless switched off.
    # Replacement order: False = publish the new lot, then delete the old one;
    # True = delete the old one first (frees a slot when the category is full).
    replace_delete_first: Mapped[bool] = mapped_column(default=False, server_default="false")
    notify_original_gone: Mapped[bool] = mapped_column(default=True, server_default="true")
    notify_replaced: Mapped[bool] = mapped_column(default=True, server_default="true")
    # When the competitor's photos cannot be moved to our account, publish the
    # copy without photos instead of skipping it (off: a copy always has them).
    copy_without_photos_on_failure: Mapped[bool] = mapped_column(default=False, server_default="false")
    # How many photos of the competitor's offer are moved; None = 3.
    copy_max_photos: Mapped[int | None] = mapped_column(nullable=True)
    # Seconds between two photo uploads of one copy; None = PHOTO_UPLOAD_PAUSE_SECONDS.
    photo_upload_pause_seconds: Mapped[float | None] = mapped_column(nullable=True)
    # At most this many offers of one seller are copied (0 = no limit); None = 2.
    copy_max_per_seller: Mapped[int | None] = mapped_column(nullable=True)
    # A copy's price = the price seen in the original times this (None = 1, same price).
    copy_price_multiplier: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    # Interface language (uk | en); None = chosen from the browser.
    language: Mapped[str | None] = mapped_column(String(5), nullable=True)
