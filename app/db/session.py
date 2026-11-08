from sqlalchemy import URL, create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


def create_database_engine():
    database_url = URL.create(
        drivername="postgresql+psycopg",
        username=settings.DB_USER,
        password=settings.DB_PASSWORD,
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        database=settings.DB_NAME,
    )
    return create_engine(database_url, pool_pre_ping=True)


_engine = None
_session_factory = None


def get_engine():
    global _engine
    if _engine is None:
        _engine = create_database_engine()
    return _engine


def SessionLocal():
    """Create a database session using the lazy PostgreSQL engine."""
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(),
            autoflush=False,
            autocommit=False,
        )
    return _session_factory()


class LazyEngine:
    """Proxy preserving the engine interface without eager initialization."""

    def __getattr__(self, name):
        return getattr(get_engine(), name)

    def connect(self):
        return get_engine().connect()

    def dispose(self):
        if _engine is not None:
            _engine.dispose()


engine = LazyEngine()


def get_db():
    """FastAPI dependency: one database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
