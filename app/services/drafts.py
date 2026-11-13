from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.errors import ServiceError
from app.db.models import ListingDraft, Product
from app.services.funpay_categories import require_active_subcategory


TITLE_MAX_LENGTH = 200
# FunPay rejects a description with more lines ("Занадто багато рядків").
# Verified on 2026-11-12: 30 lines are accepted, 31 are not; empty lines count.
DESCRIPTION_MAX_LINES = 30


def description_lines(text: str | None) -> int:
    return len((text or "").replace("\r\n", "\n").split("\n")) if (text or "").strip() else 0


def fit_description(text: str | None, max_lines: int = DESCRIPTION_MAX_LINES) -> str | None:
    """Make a description fit FunPay's line limit without dropping any text.

    Empty lines go first (they only add spacing); if it is still too long, the
    overflow is joined onto the last allowed line.
    """
    if text is None:
        return None
    lines = text.replace("\r\n", "\n").split("\n")
    if len(lines) <= max_lines:
        return text
    lines = [line for line in lines if line.strip()]
    if len(lines) > max_lines:
        head, tail = lines[: max_lines - 1], lines[max_lines - 1:]
        lines = head + [" ".join(line.strip() for line in tail)]
    return "\n".join(lines)


class DraftValidationError(ServiceError):
    """Draft cannot be saved or marked as ready; `errors` lists reasons."""

    status_code = 422

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__(" ".join(errors))


def draft_defaults_from_product(product: Product) -> dict:
    """Values a new draft inherits from its product."""

    return {
        "title": product.name[:TITLE_MAX_LENGTH],
        "description": (product.description or "").strip(),
        "price": product.sale_price,
        "funpay_subcategory_id": product.funpay_subcategory_id,
    }


def check_subcategory(db: Session, category_id: int | None) -> None:
    if category_id is None:
        return

    try:
        require_active_subcategory(db, category_id)
    except ValueError as exc:
        raise DraftValidationError([str(exc)]) from None


def get_readiness_errors(db: Session, draft: ListingDraft) -> list[str]:
    """Reasons why the draft cannot be published yet."""

    errors = []

    if not (draft.title or "").strip():
        errors.append("Вкажи заголовок.")

    if not (draft.description or "").strip():
        errors.append("Вкажи опис.")
    for label, text in (("Опис", draft.description), ("Опис англійською", draft.description_en)):
        lines = description_lines(text)
        if lines > DESCRIPTION_MAX_LINES:
            errors.append(
                f"{label} має {lines} рядків, а FunPay приймає не більше {DESCRIPTION_MAX_LINES} "
                "(порожні рядки теж рахуються)."
            )

    if draft.price is None or Decimal(draft.price) <= 0:
        errors.append("Вкажи ціну більшу за 0.")

    if draft.funpay_subcategory_id is None:
        errors.append("Обери категорію FunPay.")
    else:
        try:
            require_active_subcategory(db, draft.funpay_subcategory_id)
        except ValueError as exc:
            errors.append(str(exc))

    if draft.product_id is not None:
        product = db.get(Product, draft.product_id)
        if product is None:
            errors.append("\u0422\u043e\u0432\u0430\u0440 \u0447\u0435\u0440\u043d\u0435\u0442\u043a\u0438 \u043d\u0435 \u0437\u043d\u0430\u0439\u0434\u0435\u043d\u043e.")
        elif not product.is_active:
            errors.append("\u0422\u043e\u0432\u0430\u0440 \u043d\u0435\u0430\u043a\u0442\u0438\u0432\u043d\u0438\u0439.")

    return errors


def ensure_ready_for_publication(db: Session, draft: ListingDraft) -> None:
    errors = get_readiness_errors(db, draft)
    if errors:
        raise DraftValidationError(errors)


# Offer states meaning the FunPay offer no longer exists.
_GONE_OFFER_STATES = ("deleted", "missing")


def draft_delete_blocker(db: Session, draft: ListingDraft) -> str | None:
    """Why the draft cannot be deleted, or None when only dead history remains.

    History of cancelled/failed attempts and of offers already removed from
    FunPay is deleted together with the draft. A draft is kept while it is in
    the queue, has a live FunPay offer, or an unresolved uncertain publish
    (an unlinked offer might exist and must stay reconcilable).
    """
    from sqlalchemy import select

    from app.db.models import Publication
    from app.db.models.publication import PUBLICATION_ACTIVE_STATUSES
    from app.services.funpay_publisher import UNCERTAIN_PUBLISH_MARKER

    publications = db.scalars(select(Publication).where(Publication.draft_id == draft.id))
    for publication in publications:
        if publication.status in PUBLICATION_ACTIVE_STATUSES:
            return "Чернетка стоїть у черзі публікації. Спершу скасуй завдання."
        if publication.status == "published" and publication.offer_state not in _GONE_OFFER_STATES:
            return (
                f"Для чернетки є опублікований лот #{publication.funpay_offer_id} на FunPay. "
                "Спершу видали лот у розділі «Публікації» (або синхронізуй стан, якщо його вже немає)."
            )
        if publication.status == "failed" and (publication.error_message or "").startswith(
            UNCERTAIN_PUBLISH_MARKER
        ):
            return (
                "Остання публікація чернетки невизначена: на FunPay може бути створений лот. "
                "Спершу повтори публікацію, щоб бот його знайшов, або перевір FunPay вручну."
            )
    return None


def delete_draft_with_history(db: Session, draft: ListingDraft) -> None:
    """Delete the draft and its finished publication history (no commit)."""
    from sqlalchemy import delete

    from app.db.models import Publication

    reason = draft_delete_blocker(db, draft)
    if reason:
        raise ServiceError(reason, 409)
    db.execute(delete(Publication).where(Publication.draft_id == draft.id))
    db.delete(draft)
