from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import FunPayCategory, ListingDraft, Product, Publication
from app.db.session import Base
from app.integrations.funpay.offers import OwnOffer
from app.jobs.publication_worker import (
    INTERRUPTED_MESSAGE,
    process_due_publications,
    recover_interrupted_publications,
)
from app.services.funpay_publisher import (
    UNCERTAIN_PUBLISH_MARKER,
    PermanentPublishError,
    PublishResult,
    TransientPublishError,
)


def add_ready_draft(db, category_id, title="Test listing"):
    product = Product(name="Test product", description="Test description")
    db.add(product)
    db.flush()

    draft = ListingDraft(
        product_id=product.id,
        title=title,
        description="Test listing description",
        price=Decimal("12.50"),
        funpay_subcategory_id=category_id,
        extra_fields={"server_id": "194"},
        status="ready",
    )
    db.add(draft)
    db.flush()
    return draft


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
        game = FunPayCategory(kind="game", funpay_id=24, name="Aion", region="EU, NA")
        db.add(game)
        db.flush()

        db.add_all([
            FunPayCategory(kind="lots", funpay_id=44, name="Аккаунты", parent_id=game.id),
            FunPayCategory(kind="chips", funpay_id=26, name="Кинары", parent_id=game.id),
        ])
        db.flush()

        draft = add_ready_draft(db, lots_id(db))
        db.add(Publication(draft_id=draft.id, status="pending"))
        db.commit()

    yield TestingSessionLocal

    Base.metadata.drop_all(engine)
    engine.dispose()


def lots_id(db):
    return db.scalars(
        select(FunPayCategory.id).where(FunPayCategory.kind == "lots")
    ).one()


def get_publication(session_factory):
    with session_factory() as db:
        return db.scalars(select(Publication)).one()


def run(session_factory, publisher, **kwargs):
    return process_due_publications(
        publisher=publisher,
        session_factory=session_factory,
        **kwargs,
    )


def test_successful_publication(session_factory):
    requests = []

    def publisher(request):
        requests.append(request)
        return PublishResult(offer_id=80950698, url="https://funpay.com/lots/offerEdit?node=44&offer=80950698")

    assert run(session_factory, publisher) == 1

    request = requests[0]
    assert request.node_id == 44
    assert request.title == "Test listing"
    assert request.price == Decimal("12.50")
    assert request.extra_fields == {"server_id": "194"}
    assert request.make_active is True

    publication = get_publication(session_factory)
    assert publication.status == "published"
    assert publication.funpay_offer_id == 80950698
    assert publication.external_url.endswith("offer=80950698")
    assert publication.published_at is not None
    assert publication.attempts == 1
    assert publication.error_message is None

    with session_factory() as db:
        assert db.get(ListingDraft, publication.draft_id).status == "published"


def test_worker_persists_own_offer_snapshot_before_publication(session_factory):
    def publisher(request, before_save):
        before_save([
            OwnOffer(offer_id=707, summary="Older own offer", amount="1", price=Decimal("1"), is_active=True)
        ])
        return PublishResult(offer_id=808, url="https://funpay.com/lots/offer?id=808")

    publisher.supports_before_save = True
    run(session_factory, publisher)
    publication = get_publication(session_factory)
    assert publication.status == "published"
    assert publication.source_offer_snapshot == [707]


def test_reused_offer_is_reported(session_factory):
    run(session_factory, lambda request: PublishResult(offer_id=1, url="u", reused=True))

    publication = get_publication(session_factory)
    assert publication.status == "published"
    assert "новий не створювався" in publication.error_message


def test_permanent_error_fails_without_retry(session_factory):
    def publisher(request):
        raise PermanentPublishError("Short description: Заповніть це поле.")

    run(session_factory, publisher)

    publication = get_publication(session_factory)
    assert publication.status == "failed"
    assert publication.error_message == "Short description: Заповніть це поле."
    assert publication.next_attempt_at is None


def test_transient_error_is_retried_until_limit(session_factory):
    calls = []

    def publisher(request):
        calls.append(request)
        raise TransientPublishError("Немає зв'язку з FunPay: ConnectTimeout.")

    run(session_factory, publisher, max_attempts=2, retry_delay_seconds=60)

    publication = get_publication(session_factory)
    assert publication.status == "pending"
    assert publication.attempts == 1
    assert publication.next_attempt_at is not None
    assert "Спроба 1 з 2" in publication.error_message

    # Not due yet.
    assert run(session_factory, publisher, max_attempts=2) == 0

    with session_factory() as db:
        db.get(Publication, publication.id).next_attempt_at = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        )
        db.commit()

    assert run(session_factory, publisher, max_attempts=2) == 1

    publication = get_publication(session_factory)
    assert publication.status == "failed"
    assert publication.attempts == 2
    assert len(calls) == 2


def test_unexpected_error_fails(session_factory):
    def publisher(request):
        raise RuntimeError("boom")

    run(session_factory, publisher)

    publication = get_publication(session_factory)
    assert publication.status == "failed"
    assert "RuntimeError: boom" in publication.error_message


def test_draft_no_longer_ready_is_not_published(session_factory):
    with session_factory() as db:
        db.scalars(select(ListingDraft)).one().status = "draft"
        db.commit()

    def publisher(request):
        raise AssertionError("must not be called")

    run(session_factory, publisher)

    publication = get_publication(session_factory)
    assert publication.status == "failed"
    assert "Готова" in publication.error_message


def test_chips_category_is_rejected(session_factory):
    with session_factory() as db:
        chips = db.scalars(
            select(FunPayCategory).where(FunPayCategory.kind == "chips")
        ).one()
        db.scalars(select(ListingDraft)).one().funpay_subcategory_id = chips.id
        db.commit()

    run(session_factory, lambda request: PublishResult(offer_id=1, url="u"))

    publication = get_publication(session_factory)
    assert publication.status == "failed"
    assert "chips" in publication.error_message


def test_without_publisher_leaves_job_pending(session_factory):
    assert run(session_factory, None) == 0
    assert get_publication(session_factory).status == "pending"


def test_rejects_invalid_limit(session_factory):
    with pytest.raises(ValueError, match="limit"):
        run(session_factory, lambda request: None, limit=0)


def test_future_scheduled_publication_stays_pending(session_factory):
    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()
        publication.scheduled_at = datetime.now(timezone.utc) + timedelta(days=1)
        db.commit()

    assert run(session_factory, lambda request: PublishResult(1, "u")) == 0
    assert get_publication(session_factory).status == "pending"


def test_due_scheduled_publication_is_processed(session_factory):
    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()
        publication.scheduled_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()

    assert run(session_factory, lambda request: PublishResult(1, "u")) == 1
    assert get_publication(session_factory).status == "published"


def test_respects_batch_limit_and_pauses_between_tasks(session_factory):
    with session_factory() as db:
        for index in range(2):
            draft = add_ready_draft(db, lots_id(db), title=f"Listing {index}")
            db.add(Publication(draft_id=draft.id, status="pending"))
        db.commit()

    pauses = []
    processed = run(
        session_factory,
        lambda request: PublishResult(1, "u"),
        limit=2,
        delay_between_seconds=5,
        sleep=pauses.append,
    )

    assert processed == 2
    assert pauses == [5]

    with session_factory() as db:
        statuses = [p.status for p in db.scalars(select(Publication))]
        assert statuses.count("published") == 2
        assert statuses.count("pending") == 1


def test_recover_interrupted_publications(session_factory):
    with session_factory() as db:
        db.scalars(select(Publication)).one().status = "processing"
        db.commit()

    assert recover_interrupted_publications(session_factory) == 1

    publication = get_publication(session_factory)
    assert publication.status == "failed"
    assert publication.error_message == INTERRUPTED_MESSAGE
    assert publication.error_message.startswith(UNCERTAIN_PUBLISH_MARKER)


def test_uncertain_retry_preserves_no_create_marker(session_factory):
    from app.services.publications import retry_publication

    with session_factory() as db:
        publication = db.scalars(select(Publication)).one()
        publication.status = "failed"
        publication.error_message = f"{UNCERTAIN_PUBLISH_MARKER} manual check"
        db.commit()
        retried = retry_publication(db, publication.id)
        assert retried.status == "pending"
        assert retried.error_message.startswith(UNCERTAIN_PUBLISH_MARKER)


def test_offers_of_other_drafts_are_passed_as_linked(session_factory):
    with session_factory() as db:
        other = add_ready_draft(db, lots_id(db), title="Other")
        db.add(Publication(draft_id=other.id, status="published", funpay_offer_id=555))
        own_draft = db.scalars(
            select(ListingDraft).where(ListingDraft.title == "Test listing")
        ).one()
        own_draft.source_offer_id = 777
        db.commit()

    requests = []

    def publisher(request):
        requests.append(request)
        return PublishResult(offer_id=1, url="u", warning="Лот мав бути активним")

    run(session_factory, publisher)

    assert requests[0].linked_offer_ids == frozenset({555})
    assert requests[0].source_offer_id == 777
    publication = get_publication_for_offer(session_factory, 1)
    assert publication.error_message == "Лот мав бути активним"


def get_publication_for_offer(session_factory, offer_id):
    with session_factory() as db:
        return db.scalars(
            select(Publication).where(Publication.funpay_offer_id == offer_id)
        ).one()
