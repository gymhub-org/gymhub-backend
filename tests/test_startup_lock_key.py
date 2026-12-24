"""The startup lock and the catalog migration lock must use different advisory keys.

The startup sequence holds the startup lock on one connection while the catalog migration takes its
own lock on another connection of the same process. PostgreSQL advisory locks are per session, so
with equal keys the process would wait for itself forever and the server would never start.
"""
from app import startup_lock
from app.catalog import migrations


def test_startup_lock_key_differs_from_catalog_migration_lock():
    assert startup_lock.STARTUP_LOCK_KEY != migrations._ADVISORY_LOCK_KEY
