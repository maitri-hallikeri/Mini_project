"""
Shared pytest fixtures for the CLOUDSHIELD backend test suite.

Owner: Member 3 (backend core).

Fixtures:
  client     — HTTPX TestClient backed by a fresh in-memory SQLite database.
  db_session — Raw SQLAlchemy Session for the in-memory database (repo tests).
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_db_session
from app.models.base import Base

TEST_DATABASE_URL = "sqlite://"  # pure in-memory, no file


@pytest.fixture(autouse=True)
def _no_docker(monkeypatch):
    """Keep unit tests away from the host Docker daemon.

    NginxRuleWriter falls back to the local nginx binary (a no-op in
    CI/dev), so tests never exec into or reload the real containers.
    """
    try:
        import docker

        def _unreachable(*args, **kwargs):
            raise RuntimeError("Docker daemon disabled in unit tests")

        monkeypatch.setattr(docker, "from_env", _unreachable)
    except ImportError:
        pass  # docker SDK not installed — nothing to block


@pytest.fixture(scope="function")
def db_engine():
    """Fresh in-memory SQLite engine for one test function.

    Uses a StaticPool so every connection in the test sees the same in-memory
    database (required for SQLAlchemy's session override to work correctly).
    """
    from sqlalchemy.pool import StaticPool

    engine = create_engine(
        TEST_DATABASE_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    yield engine
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture(scope="function")
def db_session(db_engine):
    """SQLAlchemy Session connected to the in-memory test database."""
    factory = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="function")
def client(db_engine):
    """
    HTTPX TestClient wired to a fresh in-memory SQLite database.

    get_db_session is overridden so every request uses the test engine
    instead of the real on-disk database.  PIPELINE_ENABLED is forced
    to false so the scheduler never starts during tests.
    """
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
    os.environ["PIPELINE_ENABLED"] = "false"

    from app.core import database as db_module  # noqa: PLC0415
    from app.core.config import get_settings  # noqa: PLC0415
    from app.main import create_app  # noqa: PLC0415

    get_settings.cache_clear()
    db_module.engine = db_engine
    test_session_factory = sessionmaker(bind=db_engine, autocommit=False, autoflush=False)
    db_module.SessionLocal = test_session_factory

    # Ensure all ORM tables exist on the test engine (create_all_tables()
    # in the app lifespan may already run but on the wrong engine object).
    Base.metadata.create_all(bind=db_engine)

    application = create_app()

    def _override_get_db_session():
        session = test_session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db_session] = _override_get_db_session

    with TestClient(application, raise_server_exceptions=True) as c:
        yield c

    get_settings.cache_clear()
