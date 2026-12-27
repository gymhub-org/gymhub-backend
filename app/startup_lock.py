"""Serialize the database migration across containers.

``app.migrate`` runs once before the workers of a container start, but two containers of a rolling
deploy could still overlap. On PostgreSQL it holds a session-level advisory lock for the whole run;
the second one waits and then finds nothing left to do. SQLite (local development) needs no lock.
"""
from typing import Optional

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

STARTUP_LOCK_KEY = 7_204_002  # arbitrary, the same in every container; must differ from the catalog migration lock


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
