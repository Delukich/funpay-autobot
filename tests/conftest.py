import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import categories, drafts, products, publications, settings
from app.db.session import Base
from app.main import app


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

    for module in (categories, drafts, products, publications, settings):
        app.dependency_overrides[module.get_db] = override_get_db

    # Without a `with` block the lifespan (publication worker) is not run,
    # so nothing touches the real database.
    yield TestClient(app)

    app.dependency_overrides.clear()
