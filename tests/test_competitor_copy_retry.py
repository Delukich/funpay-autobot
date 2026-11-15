from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.errors import ServiceError
from app.db.models import FunPayCategory, ListingDraft, Publication
from app.services import competitor_copy


class FakeDB:
    def __init__(self):
        self.category = SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44)
        self.draft = None
        self.publication = None

    def get(self, model, identifier):
        if model is FunPayCategory:
            return self.category
        if model is ListingDraft:
            return self.draft
        if model is Publication:
            return self.publication
        return None

    def scalar(self, statement):
        return self.publication

    def add(self, item):
        if isinstance(item, ListingDraft):
            self.draft = item
        elif isinstance(item, Publication):
            self.publication = item
            item.id = 1

    def flush(self):
        self.draft.id = 1

    def commit(self):
        pass

    def refresh(self, item):
        pass


class FakeClient:
    def get_own_offers(self, node_id):
        return []


@pytest.fixture
def retry_env(monkeypatch):
    db = FakeDB()
    source = SimpleNamespace(
        market=SimpleNamespace(title="Source title", price=Decimal("3"), params={}, amount=None),
        detail=SimpleNamespace(short_description="Short", description="Original detailed facts",
                               params={}, images=[]),
        category="Category", game="Game", node_id=44,
    )
    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr(competitor_copy, "cached_page_and_form", lambda *a: (
        SimpleNamespace(labels={}, value_labels={}),
        SimpleNamespace(get=lambda name: None, fields=[]),
    ))
    monkeypatch.setattr(competitor_copy, "load_source_offer", lambda *a, **k: source)
    monkeypatch.setattr(competitor_copy, "remember_funpay_currency", lambda *a: None)
    monkeypatch.setattr(competitor_copy, "_map_source_params", lambda *a: {})
    monkeypatch.setattr(competitor_copy, "copy_target_price", lambda price, multiplier: price)
    monkeypatch.setattr(competitor_copy, "seller_price_for", lambda *a: Decimal("3"))
    monkeypatch.setattr(competitor_copy, "get_readiness_errors", lambda *a: [])
    monkeypatch.setattr(competitor_copy, "build_offer_values", lambda *a: {})
    return db, source


def install_ai(monkeypatch, retry_prompts):
    def generate(title, description, facts, *, deadline=None, refusal_reason=None):
        retry_prompts.append(refusal_reason)
        postfix = "repaired" if refusal_reason else "initial"
        return {
            "ru": {"title": f"Назва {postfix}", "description": "Факти з джерела"},
            "en": {"title": f"Title {postfix}", "description": "Complete source facts."},
        }

    monkeypatch.setattr(competitor_copy, "rewrite_listing_bilingual", generate)


def test_funpay_english_rejection_gets_one_ai_rewrite_with_reason(retry_env, monkeypatch):
    db, _source = retry_env
    retry_prompts = []
    install_ai(monkeypatch, retry_prompts)
    attempts = []

    def process(db, publication_id, publisher, *_args):
        attempts.append(db.draft.title_en)
        if len(attempts) == 1:
            db.publication.status = "failed"
            db.publication.error_message = (
                "Заповніть усі поля. Detailed description: Складання некоректного англійського опису є порушенням наших правил."
            )
        else:
            db.publication.status = "published"
            db.publication.funpay_offer_id = 82205532
            db.publication.external_url = "https://funpay.com/lots/offer?id=82205532"

    monkeypatch.setattr("app.jobs.publication_worker._process_one", process)
    result = competitor_copy._copy_and_publish_source_offer_locked(
        db, FakeClient(), 934, 79002607,
    )

    assert result["offer_id"] == 82205532
    assert attempts == ["Title initial", "Title repaired"]
    assert retry_prompts[0] is None
    assert "Detailed description:" in retry_prompts[1]
    assert db.publication.attempts == 2


def test_second_funpay_rejection_is_terminal_and_never_reposts_same_copy(retry_env, monkeypatch):
    db, _source = retry_env
    retry_prompts = []
    install_ai(monkeypatch, retry_prompts)
    attempts = []
    rejection = "Заповніть усі поля. Detailed description: Некоректний англійський опис."

    def process(db, publication_id, publisher, *_args):
        attempts.append(db.draft.title_en)
        db.publication.status = "failed"
        db.publication.error_message = rejection

    monkeypatch.setattr("app.jobs.publication_worker._process_one", process)
    with pytest.raises(ServiceError, match="Detailed description"):
        competitor_copy._copy_and_publish_source_offer_locked(db, FakeClient(), 934, 79002607)

    with pytest.raises(ServiceError, match="Той самий текст повторно не надсилався"):
        competitor_copy._copy_and_publish_source_offer_locked(db, FakeClient(), 934, 79002607)

    assert attempts == ["Title initial", "Title repaired"]
    assert retry_prompts[1] is not None
    assert db.publication.error_message.startswith(competitor_copy.DESCRIPTION_RETRY_MARKER)


def test_repaired_text_waits_for_normal_pacing_before_retry(retry_env, monkeypatch):
    db, _source = retry_env
    retry_prompts = []
    install_ai(monkeypatch, retry_prompts)
    attempts = []
    rejection = "Заповніть усі поля. Detailed description: Некоректний англійський опис."

    def process(db, publication_id, publisher, *_args):
        attempts.append(db.draft.title_en)
        if len(attempts) == 1:
            db.publication.status = "failed"
            db.publication.error_message = rejection
        else:
            db.publication.status = "published"
            db.publication.funpay_offer_id = 82205532
            db.publication.external_url = "https://funpay.com/lots/offer?id=82205532"

    monkeypatch.setattr("app.jobs.publication_worker._process_one", process)
    checks = iter([None, ServiceError("Антиспам-пауза: зачекай.", 429)])

    def check_pacing(db):
        result = next(checks)
        if result is not None:
            raise result

    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", check_pacing)

    with pytest.raises(ServiceError, match="Антиспам-пауза"):
        competitor_copy._copy_and_publish_source_offer_locked(db, FakeClient(), 934, 79002607)

    assert attempts == ["Title initial"]
    assert db.publication.error_message.startswith(competitor_copy.DESCRIPTION_RETRY_READY_MARKER)

    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    result = competitor_copy._copy_and_publish_source_offer_locked(db, FakeClient(), 934, 79002607)

    assert result["offer_id"] == 82205532
    assert attempts == ["Title initial", "Title repaired"]
