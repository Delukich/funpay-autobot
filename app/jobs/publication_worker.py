
import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import FunPayCategory, ListingDraft, Publication
from app.db.models.category import CATEGORY_KIND_LOTS
from app.db.models.publication import OFFER_STATE_ACTIVE, OFFER_STATE_INACTIVE
from app.db.session import SessionLocal
from app.services import publish_pacing
from app.services.drafts import get_readiness_errors
from app.services.funpay_publisher import (
    PermanentPublishError,
    PublishError,
    Publisher,
    PublishRequest,
    UNCERTAIN_PUBLISH_MARKER,
)

logger = logging.getLogger(__name__)

INTERRUPTED_MESSAGE = (
    f"{UNCERTAIN_PUBLISH_MARKER} Виконання перервано перезапуском застосунку. "
    "Лот міг бути створений: перевір FunPay; автоматичне повторне створення заблоковано."
)


def build_publish_request(
    db: Session,
    draft: ListingDraft,
    publication: Publication,
) -> PublishRequest:
    """Publication data from a draft; the draft is re-validated first."""

    if draft.status != "ready":
        raise PermanentPublishError(
            "Чернетка більше не має статусу «Готова»."
        )

    errors = get_readiness_errors(db, draft)
    if errors:
        raise PermanentPublishError(" ".join(errors))

    category = db.get(FunPayCategory, draft.funpay_subcategory_id)
    if category.kind != CATEGORY_KIND_LOTS:
        raise PermanentPublishError(
            "Автоматична публікація підтримує лише категорії лотів (lots), "
            "а не валюту (chips)."
        )

    linked_offer_ids = frozenset(
        db.scalars(
            select(Publication.funpay_offer_id).where(
                Publication.funpay_offer_id.is_not(None),
                Publication.draft_id != draft.id,
            )
        )
    )
    return PublishRequest(
        node_id=category.funpay_id,
        linked_offer_ids=linked_offer_ids,
        title=draft.title,
        title_en=draft.title_en,
        description=draft.description,
        description_en=draft.description_en,
        price=Decimal(draft.price),
        amount=draft.amount,
        extra_fields={
            str(name): value if isinstance(value, bool) else str(value)
            for name, value in (draft.extra_fields or {}).items()
            if value is not None and (isinstance(value, bool) or str(value).strip())
        },
        make_active=publication.make_active,
        auto_delivery_items=tuple(
            line for line in (draft.auto_delivery_items or "").splitlines() if line.strip()
        ),
        auto_delivery_enabled=draft.auto_delivery_enabled,
        payment_msg=draft.payment_msg,
        payment_msg_en=draft.payment_msg_en,
        images=draft.images,
        source_offer_id=draft.source_offer_id,
        allow_create=not (publication.error_message or "").startswith(UNCERTAIN_PUBLISH_MARKER),
        known_existing_offer_ids=(
            frozenset(publication.source_offer_snapshot)
            if publication.source_offer_snapshot is not None
            else None
        ),
    )


def recover_interrupted_publications(
    session_factory: Callable[[], Session] = SessionLocal,
) -> int:
    """Fail tasks left in "processing" by a crash or restart.

    They are not retried automatically: the offer may already exist.
    """

    with session_factory() as db:
        publications = list(
            db.scalars(select(Publication).where(Publication.status == "processing"))
        )
        for publication in publications:
            publication.status = "failed"
            publication.error_message = INTERRUPTED_MESSAGE
        db.commit()
        return len(publications)


def process_due_publications(
    publisher: Publisher | None = None,
    limit: int = 10,
    session_factory: Callable[[], Session] = SessionLocal,
    max_attempts: int = 3,
    retry_delay_seconds: int = 60,
    delay_between_seconds: float = 0,
    sleep: Callable[[float], None] = time.sleep,
    notify: Callable[[str], None] | None = None,
    pacing: bool = False,
) -> int:
    """
    Process the tasks that are ready to run.

    pacing=True: one publication at a time, with a random anti-spam pause
    between publications and a daily limit (see app/services/publish_pacing.py).

    publisher is the function that really publishes to FunPay. Until one is
    passed, the tasks stay unchanged.
    Returns the number of processed tasks.
    """
    if publisher is None:
        return 0

    if limit < 1:
        raise ValueError("limit повинен бути більшим за 0.")

    if max_attempts < 1:
        raise ValueError("max_attempts повинен бути більшим за 0.")

    if pacing:
        with publish_pacing.try_exclusive_publish() as acquired:
            if not acquired:
                return 0
            db = session_factory()
            try:
                reason = publish_pacing.blocking_reason(db)
            finally:
                db.close()
            if reason:
                logger.debug(
                    "Publication worker is waiting: %s.",
                    publish_pacing.english_blocking_reason(reason),
                )
                return 0
            # After one offer the random pause applies, so take one per cycle.
            return process_due_publications(
                publisher, 1, session_factory, max_attempts, retry_delay_seconds,
                0, sleep, notify, pacing=False,
            )

    db = session_factory()
    try:
        now = datetime.now(timezone.utc)

        statement = (
            select(Publication)
            .where(
                Publication.status == "pending",
                or_(
                    Publication.scheduled_at.is_(None),
                    Publication.scheduled_at <= now,
                ),
                or_(
                    Publication.next_attempt_at.is_(None),
                    Publication.next_attempt_at <= now,
                ),
            )
            .order_by(Publication.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )

        publications = list(db.scalars(statement).all())

        if not publications:
            return 0

        publication_ids = [item.id for item in publications]

        # Mark the tasks as busy before the external operation starts.
        for publication in publications:
            publication.status = "processing"
            publication.attempts += 1
            publication.next_attempt_at = None

        db.commit()

        for index, publication_id in enumerate(publication_ids):
            if index and delay_between_seconds:
                # Do not hit FunPay with a burst of requests.
                sleep(delay_between_seconds)

            _process_one(
                db,
                publication_id,
                publisher,
                max_attempts,
                retry_delay_seconds,
                notify,
            )

        return len(publication_ids)

    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _process_one(
    db: Session,
    publication_id: int,
    publisher: Publisher,
    max_attempts: int,
    retry_delay_seconds: int,
    notify: Callable[[str], None] | None = None,
) -> None:
    publication = db.get(Publication, publication_id)
    if publication is None:
        return

    draft_title = None

    try:
        draft = db.get(ListingDraft, publication.draft_id)
        if draft is None:
            raise PermanentPublishError("Чернетку для публікації не знайдено.")

        draft_title = draft.title
        request = build_publish_request(db, draft, publication)
        if getattr(publisher, "supports_before_save", False):
            def persist_pre_save_snapshot(offers):
                tracked = db.get(Publication, publication_id)
                if tracked is not None:
                    tracked.source_offer_snapshot = [offer.offer_id for offer in offers]
                    db.commit()

            result = publisher(request, before_save=persist_pre_save_snapshot)
        else:
            result = publisher(request)

    except Exception as exc:
        db.rollback()
        publication = db.get(Publication, publication_id)
        if publication is not None:
            _record_failure(publication, exc, max_attempts, retry_delay_seconds)
            db.commit()
            # Only the final outcome is reported, not every retry.
            if notify is not None and publication.status == "failed":
                notify(
                    f"❌ Публікація #{publication.id} не вдалася"
                    f"{f': {draft_title}' if draft_title else ''}\n"
                    f"{publication.error_message}"
                )
        return

    publication.status = "published"
    publication.published_at = datetime.now(timezone.utc)
    publication.funpay_offer_id = result.offer_id
    publication.funpay_node_id = request.node_id
    publication.external_url = result.url
    if result.is_active is not None:
        publication.offer_state = (
            OFFER_STATE_ACTIVE if result.is_active else OFFER_STATE_INACTIVE
        )
        publication.offer_price = request.price
        publication.offer_checked_at = publication.published_at
    notes = []
    if result.reused:
        notes.append(
            "Лот із такою назвою вже був на FunPay — прив'язано його, "
            "новий не створювався."
        )
    if result.warning:
        notes.append(result.warning)
    publication.error_message = " ".join(notes) or None
    draft.status = "published"
    db.commit()

    if notify is not None:
        text = (
            f"✅ Опубліковано на FunPay: {draft.title}\n"
            f"Лот #{result.offer_id}: {result.url}"
        )
        if publication.error_message:
            text += f"\n{publication.error_message}"
        notify(text)

    logger.info(
        "Publication %s: draft %s -> FunPay offer %s%s",
        publication.id,
        draft.id,
        result.offer_id,
        " (existing)" if result.reused else "",
    )


def _record_failure(
    publication: Publication,
    exc: Exception,
    max_attempts: int,
    retry_delay_seconds: int,
) -> None:
    was_uncertain = (publication.error_message or "").startswith(UNCERTAIN_PUBLISH_MARKER)
    if isinstance(exc, PublishError):
        message = exc.message
    else:
        # Unknown errors are not retried: the offer state is unclear.
        logger.exception("Unexpected error in publication %s", publication.id)
        message = f"{type(exc).__name__}: {exc}"

    if was_uncertain and not message.startswith(UNCERTAIN_PUBLISH_MARKER):
        message = f"{UNCERTAIN_PUBLISH_MARKER} {message} Автоматичне створення залишається заблокованим; потрібна ручна звірка."

    retry = (
        isinstance(exc, PublishError)
        and exc.retryable
        and publication.attempts < max_attempts
    )

    if retry:
        delay = retry_delay_seconds * 2 ** (publication.attempts - 1)
        publication.status = "pending"
        publication.next_attempt_at = datetime.now(timezone.utc) + timedelta(
            seconds=delay
        )
        message = (
            f"{message} Спроба {publication.attempts} з {max_attempts}, "
            f"наступна через {delay} с."
        )
    else:
        publication.status = "failed"

    publication.error_message = message[:4000]
    if isinstance(exc, PublishError):
        detail = exc.diagnostic_detail()
    else:
        detail = type(exc).__name__
    logger.warning(
        "Publication %s failed with %s (attempt %s/%s; retryable=%s).",
        publication.id,
        detail,
        publication.attempts,
        max_attempts,
        retry,
    )
