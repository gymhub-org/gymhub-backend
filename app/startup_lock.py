"""Serialize the startup migrations across worker processes.

Every uvicorn worker imports ``app.main`` and so runs the schema creation, the column migrations and
the seeds. They are idempotent, but two workers doing them at the same time can race (two ``ALTER
TABLE``, two inserts of the same seed row). On PostgreSQL the first worker takes a session-level
advisory lock for the whole startup sequence; the others wait for it and then find nothing left to do.
SQLite (tests, local development) runs a single process, so there it is a no-op.
"""
from typing import Optional

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

STARTUP_LOCK_KEY = 7_204_002  # arbitrary, the same in every worker; must differ from the catalog migration lock


def acquire(engine: Engine) -> Optional[Connection]:
    """Block until this process holds the startup lock; returns the connection that holds it."""
    if engine.dialect.name != "postgresql":
        return None
    conn = engine.connect()
    conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": STARTUP_LOCK_KEY})
    conn.commit()  # the lock belongs to the session, not to the transaction
    return conn


def release(conn: Optional[Connection]) -> None:
    """Free the lock (closing the connection would free it too, so a crashed worker never keeps it)."""
    if conn is None:
        return
    try:
        conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": STARTUP_LOCK_KEY})
        conn.commit()
    finally:
        conn.close()
