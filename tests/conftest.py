import os

import pytest
from httpx import AsyncClient, ASGITransport
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Must be set before app.main is imported: modules read the settings at import time
os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("SECRET_KEY", "test-secret-key-for-testing")
os.environ.setdefault("TESTING", "true")
os.environ.setdefault("HEALTH_TOKEN_ENCRYPTION_KEY", "kKfOPiVnQwK6Jqa2Z0jUq2uQ1vOe1m8m3mQ0tq2s5xk=")

from app import consents  # noqa: E402
from app.main import app  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app import auth, models  # noqa: E402

@pytest.fixture(autouse=True)
def fake_health_provider(monkeypatch):
    """Route every health call to ``FakeHealthProvider`` unless a test picks another provider."""
    from app.health import factory
    from health_fakes import FakeHealthProvider

    monkeypatch.setitem(factory._REGISTRY, FakeHealthProvider.name, FakeHealthProvider)
    monkeypatch.setenv("HEALTH_PROVIDER", FakeHealthProvider.name)


NO_NETWORK_MODULES = ("test_catalog", "test_free_exercise_db", "test_exercise_detail", "test_owner_mapping")


@pytest.fixture(autouse=True)
def catalog_tests_never_use_the_network(request, monkeypatch):
    """The catalog works offline (spec 2.10): any attempt to open a connection fails these tests."""
    if not request.module.__name__.startswith(NO_NETWORK_MODULES):
        return

    def refuse(*args, **kwargs):
        raise AssertionError("the catalog tests must not use the network")

    import socket

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture(params=["asyncio"])
def anyio_backend(request):
    return request.param


SQLALCHEMY_DATABASE_URL = "sqlite://"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(scope="function")
def db():
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture(scope="function")
async def client(db):
    def override_get_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as ac:
        yield ac
    app.dependency_overrides.clear()


def _accept_all(db, user):
    """Consent to every purpose, so tests of the features do not repeat it (see test_consents.py)."""
    for purpose in consents.CURRENT_VERSIONS:
        consents.grant(db, user.id, purpose)


@pytest.fixture
async def auth_headers(client, db):
    # Authentication is Google-only; create the user directly and mint a JWT.
    user = models.User(email="user@test.com", name="Test User")
    db.add(user)
    db.commit()
    _accept_all(db, user)
    token = auth.create_access_token(data={"sub": user.email})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def user_b_headers(client, db):
    """A second regular user, to prove one user cannot touch another user's data."""
    user = models.User(email="user-b@test.com", name="Second User")
    db.add(user)
    db.commit()
    _accept_all(db, user)
    token = auth.create_access_token(data={"sub": user.email})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def root_headers(client, db):
    user = models.User(email="root@test.com", name="Root User", is_root=1)
    db.add(user)
    db.commit()
    _accept_all(db, user)
    token = auth.create_access_token(data={"sub": user.email})
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def sample_muscle(db):
    muscle = models.Muscle(name="pecho")
    db.add(muscle)
    db.commit()
    db.refresh(muscle)
    return muscle


@pytest.fixture
def sample_exercise(db, sample_muscle):
    exercise = models.Exercise(name="press banca", muscle_id=sample_muscle.id)
    db.add(exercise)
    db.commit()
    db.refresh(exercise)
    return exercise
