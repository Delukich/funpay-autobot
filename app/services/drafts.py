from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.errors import ServiceError
from app.db.models import ListingDraft, Product
from app.services.funpay_categories import require_active_subcategory


TITLE_MAX_LENGTH = 200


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
