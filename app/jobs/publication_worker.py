
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import ListingDraft, Publication
from app.db.session import SessionLocal


Publisher = Callable[[ListingDraft], str | None]


def process_due_publications(
    publisher: Publisher | None = None,
    limit: int = 10,
    session_factory: Callable[[], Session] = SessionLocal,
) -> int:
    """
    Обробляє готові до запуску завдання.

    publisher — функція реальної публікації на FunPay.
    Поки її не передано, завдання залишаються без змін.
    Повертає кількість оброблених завдань.
    """
    if publisher is None:
        return 0

    if limit < 1:
        raise ValueError("limit повинен бути більшим за 0.")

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
            )
            .order_by(Publication.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )

        publications = list(db.scalars(statement).all())

        if not publications:
            return 0

        publication_ids = [item.id for item in publications]

        # Позначаємо завдання як зайняті до початку зовнішньої операції.
        for publication in publications:
            publication.status = "processing"
            publication.error_message = None

        db.commit()

        processed = 0

        for publication_id in publication_ids:
            try:
                publication = db.get(Publication, publication_id)

                if publication is None:
                    continue

                draft = db.get(ListingDraft, publication.draft_id)
                if draft is None:
                    raise RuntimeError(
                        "Чернетку для публікації не знайдено."
                    )

                external_url = publisher(draft)

                publication.status = "published"
                publication.published_at = datetime.now(timezone.utc)
                publication.external_url = external_url
                publication.error_message = None
                db.commit()
                processed += 1

            except Exception as exc:
                db.rollback()

                publication = db.get(Publication, publication_id)
                if publication is not None:
                    publication.status = "failed"
                    publication.error_message = (
                        f"{type(exc).__name__}: {exc}"
                    )[:4000]
                    db.commit()

                processed += 1

        return processed

    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
