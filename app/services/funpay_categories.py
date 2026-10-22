from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models.category import FunPayCategory
from app.integrations.funpay.category_parser import parse_categories
from app.integrations.funpay.client import FunPayClient


def sync_funpay_categories(
    db: Session,
    client: FunPayClient,
) -> dict[str, int]:
    """Save categories discovered on the FunPay homepage."""

    html = client.get_homepage_html()
    items = parse_categories(html)

    if not items:
        raise RuntimeError(
            "No categories were found on the FunPay homepage. "
            "Existing database records were not changed."
        )

    now = datetime.now(timezone.utc)
    created = 0
    updated = 0

    try:
        for item in items:
            category = db.get(FunPayCategory, item.id)

            if category is None:
                category = FunPayCategory(
                    id=item.id,
                    name=item.name,
                    url=item.url,
                    kind=item.kind,
                    is_active=True,
                    synced_at=now,
                )
                db.add(category)
                created += 1
            else:
                category.name = item.name
                category.url = item.url
                category.kind = item.kind
                category.is_active = True
                category.synced_at = now
                updated += 1

        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "found": len(items),
        "created": created,
        "updated": updated,
    }


def search_funpay_categories(
    db: Session,
    query: str | None = None,
    limit: int = 50,
) -> list[FunPayCategory]:
    statement = select(FunPayCategory).where(
        FunPayCategory.is_active.is_(True)
    )

    if query and query.strip():
        statement = statement.where(
            FunPayCategory.name.ilike(f"%{query.strip()}%")
        )

    statement = statement.order_by(FunPayCategory.name).limit(limit)

    return list(db.scalars(statement).all())
