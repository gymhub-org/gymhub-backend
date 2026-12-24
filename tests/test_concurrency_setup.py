"""What running several workers with sync handlers relies on."""
import inspect

from fastapi.routing import APIRoute
from sqlalchemy import create_engine

from app import startup_lock
from app.main import app


class FakeConn:
    def __init__(self):
        self.sql: list[str] = []
        self.closed = False

    def execute(self, statement, params=None):
        self.sql.append(str(statement))

    def commit(self):
        pass

    def close(self):
        self.closed = True


class FakeEngine:
    def __init__(self, name):
        self.dialect = type("D", (), {"name": name})()
        self.conn = FakeConn()

    def connect(self):
        return self.conn


def test_sqlite_takes_no_lock():
    engine = create_engine("sqlite://")
    assert startup_lock.acquire(engine) is None
    startup_lock.release(None)  # a no-op, not an error


def test_postgresql_holds_an_advisory_lock_from_acquire_to_release():
    engine = FakeEngine("postgresql")
    conn = startup_lock.acquire(engine)
    assert conn is engine.conn and "pg_advisory_lock" in engine.conn.sql[0] and not conn.closed
    startup_lock.release(conn)
    assert "pg_advisory_unlock" in engine.conn.sql[1] and conn.closed


def test_the_lock_connection_is_closed_even_when_the_unlock_fails():
    engine = FakeEngine("postgresql")
    conn = startup_lock.acquire(engine)

    def boom(*_a, **_k):
        raise RuntimeError("connection lost")

    conn.execute = boom
    try:
        startup_lock.release(conn)
    except RuntimeError:
        pass
    assert conn.closed


def test_handlers_that_do_blocking_work_are_plain_functions():
    """Plain ``def`` handlers run in FastAPI's thread pool; an ``async def`` one would block the event loop."""
    asyncs = [r.path for r in app.routes if isinstance(r, APIRoute) and inspect.iscoroutinefunction(r.endpoint)]
    # only the routes that truly await: the exercise media fetch, the health check and the error handlers
    assert set(asyncs) <= {"/exercises/{exercise_id}/media", "/health"}, asyncs


def test_pool_size_is_configurable_with_headroom_per_worker(monkeypatch):
    from app.config import Settings

    default = Settings()
    assert (default.DB_POOL_SIZE, default.DB_MAX_OVERFLOW) == (10, 10)
    monkeypatch.setenv("DB_POOL_SIZE", "3")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "4")
    tuned = Settings()
    assert (tuned.DB_POOL_SIZE, tuned.DB_MAX_OVERFLOW) == (3, 4)
