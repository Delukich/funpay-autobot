
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import ListingDraft, Product, Publication
from app.db.session import Base
from app.jobs.publication_worker import process_due_publications


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )

    with TestingSessionLocal() as db:
        product = Product(
            name="Test product",
            description="Test description",
        )
        db.add(product)
        db.flush()

        draft = ListingDraft(
            product_id=product.id,
            title="Test listing",
            description="Test listing description",
            status="ready",
        )
        db.add(draft)
        db.flush()

        publication = Publication(
            draft_id=draft.id,
            status="pending",
            scheduled_at=None,
        )
        db.add(publication)
        db.commit()

    yield TestingSessionLocal

    Base.metadata.drop_all(engine)
    engine.dispose()


def test_successful_publication(session_factory):
    def publisher(draft):
        assert draft.title == "Test listing"
        return "https://example.com/listing/123"

    processed = process_due_publications(
        publisher=publisher,
        session_factory=session_factory,
    )

    assert processed == 1

    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()

        assert publication.status == "published"
        assert publication.external_url == (
            "https://example.com/listing/123"
        )
        assert publication.published_at is not None
        assert publication.error_message is None


def test_failed_publication(session_factory):
    def publisher(draft):
        raise RuntimeError("Test publication error")

    processed = process_due_publications(
        publisher=publisher,
        session_factory=session_factory,
    )

    assert processed == 1

    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()

        assert publication.status == "failed"
        assert "Test publication error" in publication.error_message
        assert publication.published_at is None


def test_without_publisher_leaves_job_pending(session_factory):
    processed = process_due_publications(
        publisher=None,
        session_factory=session_factory,
    )

    assert processed == 0

    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()

        assert publication.status == "pending"


def test_rejects_invalid_limit(session_factory):
    with pytest.raises(ValueError, match="limit"):
        process_due_publications(
            publisher=lambda draft: None,
            limit=0,
            session_factory=session_factory,
        )

from datetime import timedelta


def test_future_scheduled_publication_stays_pending(session_factory):
    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()
        publication.scheduled_at = datetime.now(timezone.utc) + timedelta(days=1)
        db.commit()

    processed = process_due_publications(
        publisher=lambda draft: "https://example.com/listing/123",
        session_factory=session_factory,
    )

    assert processed == 0

    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()
        assert publication.status == "pending"


def test_due_scheduled_publication_is_processed(session_factory):
    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()
        publication.scheduled_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()

    processed = process_due_publications(
        publisher=lambda draft: "https://example.com/listing/123",
        session_factory=session_factory,
    )

    assert processed == 1

    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()
        assert publication.status == "published"


def test_respects_batch_limit(session_factory):
    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()

        db.add_all([
            Publication(
                draft_id=publication.draft_id,
                status="pending",
                scheduled_at=None,
            )
            for _ in range(2)
        ])
        db.commit()

    processed = process_due_publications(
        publisher=lambda draft: "https://example.com/listing/123",
        limit=1,
        session_factory=session_factory,
    )

    assert processed == 1

    with session_factory() as db:
        publications = list(db.scalars(select(Publication)).all())
        assert sum(p.status == "published" for p in publications) == 1
        assert sum(p.status == "pending" for p in publications) == 2
