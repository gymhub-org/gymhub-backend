"""The service runs the chat retention by itself: at startup and then once a day."""
import asyncio
import logging
import os
import threading
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import clock, database, models, retention
from app.database import Base
from app.main import app

POSTGRES_URL = os.getenv("MIGRATION_TEST_DATABASE_URL")


@pytest.fixture
def store(monkeypatch):
    """A database that the job reaches the way it does in production: through ``app.database``."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", factory)
    yield factory
    engine.dispose()


def _seed(factory):
    with factory() as db:
        user = models.User(email="u@test.com")
        db.add(user)
        db.flush()
        for age in (400, 10):
            when = clock.utcnow() - timedelta(days=age)
            db.add(models.ChatMessage(user_id=user.id, role="user", content=f"secret-{age}", created_at=when))
        db.commit()


def _left(factory):
    with factory() as db:
        return sorted(m.content for m in db.query(models.ChatMessage))


def test_a_run_removes_old_messages_and_logs_only_counts(store, monkeypatch, caplog):
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "365")
    _seed(store)

    with caplog.at_level(logging.INFO, logger="app.retention"):
        assert retention.run_once() == {"chat_messages": 1, "chat_usage": 0}
        assert retention.run_once() == {"chat_messages": 0, "chat_usage": 0}

    assert _left(store) == ["secret-10"]
    assert "chat_messages: 1" in caplog.text
    assert "secret" not in caplog.text and "@" not in caplog.text


def test_unset_does_nothing(store, monkeypatch):
    monkeypatch.delenv("CHAT_RETENTION_DAYS", raising=False)
    _seed(store)

    assert retention.run_once() is None
    assert _left(store) == ["secret-10", "secret-400"]


@pytest.mark.parametrize("failure", ["invalid period", "database down"])
def test_a_failure_is_logged_and_never_raised(store, monkeypatch, caplog, failure):
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "12 months" if failure == "invalid period" else "365")
    if failure == "database down":
        def refuse():
            raise RuntimeError("password=hunter2")
        monkeypatch.setattr(database, "SessionLocal", refuse)

    assert retention.run_once() is None
    assert "Chat retention failed" in caplog.text
    assert "hunter2" not in caplog.text


@pytest.mark.anyio
async def test_the_service_runs_it_at_startup_and_again_and_stops_on_shutdown(monkeypatch):
    runs = []
    monkeypatch.setattr(retention, "run_once", lambda: runs.append(1))
    monkeypatch.setattr(retention, "INTERVAL_SECONDS", 0.01)

    async with app.router.lifespan_context(app):
        for _ in range(200):
            if len(runs) >= 2:
                break
            await asyncio.sleep(0.01)
    after_shutdown = len(runs)
    await asyncio.sleep(0.05)

    assert after_shutdown >= 2
    assert len(runs) == after_shutdown


@pytest.mark.anyio
async def test_a_slow_run_does_not_delay_the_start(monkeypatch):
    release = threading.Event()
    finished = []

    def slow():
        release.wait(5)
        finished.append(1)

    monkeypatch.setattr(retention, "run_once", slow)

    async with app.router.lifespan_context(app):
        assert finished == []  # the service is up while the job still runs
        release.set()

    assert finished == [1]  # shutdown waits for the run in progress


@pytest.mark.skipif(not POSTGRES_URL, reason="needs MIGRATION_TEST_DATABASE_URL (PostgreSQL)")
def test_two_workers_never_run_it_at_the_same_time(monkeypatch):
    engine = create_engine(POSTGRES_URL)
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "365")
    monkeypatch.setattr(database, "engine", engine)
    cleaned = []

    def clean(db):
        if not cleaned:
            cleaned.append(1)
            assert retention.run_once() is None  # a second worker while the first one holds the lock
        return {"chat_messages": 0, "chat_usage": 0}

    monkeypatch.setattr(retention, "clean", clean)
    try:
        assert retention.run_once() == {"chat_messages": 0, "chat_usage": 0}
        assert retention.run_once() == {"chat_messages": 0, "chat_usage": 0}  # the lock was released
    finally:
        engine.dispose()
