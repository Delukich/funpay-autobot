import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.models import FunPayCategory
from app.db.session import Base, get_db
from app.main import app
from app.services import funpay_session, publish_pacing


@pytest.fixture(autouse=True)
def interface_language_from_the_browser_only(monkeypatch):
    """Tests never read the language saved in the real database."""
    from app.services import language

    monkeypatch.setattr(language, "_saved_from_database", lambda: None)
    language._cached = (0.0, None)
    yield
    language._cached = (0.0, None)


@pytest.fixture(autouse=True)
def no_request_spacing_in_tests():
    """The shared FunPay request queue never makes the tests wait."""
    from app.integrations.funpay.throttle import THROTTLE

    THROTTLE.reset(0)
    yield
    THROTTLE.reset(0)


@pytest.fixture(autouse=True)
def no_reconcile_waiting(monkeypatch):
    """Tests do not wait for FunPay to list a saved lot."""
    from app.services import funpay_publisher

    monkeypatch.setattr(funpay_publisher, "RECONCILE_RETRY_DELAYS", (0.0, 0.0))


@pytest.fixture(autouse=True)
def no_photo_upload_pause(monkeypatch):
    """Photo uploads in tests do not wait between files."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "PHOTO_UPLOAD_PAUSE_SECONDS", 0)


@pytest.fixture(autouse=True)
def clean_publish_pacing():
    # Offer saves recorded in one test must not pace the next one.
    publish_pacing.reset()
    funpay_session.reset()
    yield
    publish_pacing.reset()
    funpay_session.reset()


@pytest.fixture
def api_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)

    yield factory

    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def client(api_session_factory):
    def override_get_db():
        db = api_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    # Without a `with` block the lifespan (publication worker) is not run,
    # so nothing touches the real database.
    yield TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        headers={
            "Origin": "http://127.0.0.1:8000",
            "Sec-Fetch-Site": "same-origin",
        },
        client=("127.0.0.1", 50000),
    )

    app.dependency_overrides.clear()


@pytest.fixture
def catalog(api_session_factory):
    """One game with an active and an inactive subcategory."""

    with api_session_factory() as db:
        game = FunPayCategory(kind="game", funpay_id=754, name="Abyss of Dungeons")
        db.add(game)
        db.flush()

        active = FunPayCategory(
            kind="lots", funpay_id=3486, name="Аккаунты", parent_id=game.id
        )
        inactive = FunPayCategory(
            kind="lots",
            funpay_id=3490,
            name="Прочее",
            parent_id=game.id,
            is_active=False,
        )
        db.add_all([active, inactive])
        db.commit()

        return {"game": game.id, "active": active.id, "inactive": inactive.id}


@pytest.fixture
def product(client, catalog):
    response = client.post(
        "/api/products",
        json={
            "name": "Акаунт рівня 60",
            "description": "Повний доступ до пошти",
            "purchase_cost": "5.00",
            "sale_price": "12.50",
            "funpay_subcategory_id": catalog["active"],
        },
    )
    assert response.status_code == 201
    return response.json()


def create_draft(client, product, **fields):
    response = client.post("/api/drafts", json={"product_id": product["id"], **fields})
    assert response.status_code == 201, response.text
    return response.json()
