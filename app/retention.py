"""Delete data past its retention period.

The service runs it at startup and then once a day (``scheduled``); ``python -m app.retention`` runs it
once by hand. Nothing is deleted until a period is configured, and running it again changes nothing.
Only the number of removed rows is reported.
"""
import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from . import clock, database, models
from .config import settings
from .log_safety import describe_error

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 24 * 60 * 60
# Arbitrary, the same in every worker; differs from the startup and catalog migration locks.
_LOCK_KEY = 7_204_003


def clean(db: Session) -> dict:
    """Remove the chat messages and rate-limit rows older than ``CHAT_RETENTION_DAYS``; rows per table."""
    days = settings.chat_retention_days()
    removed = {"chat_messages": 0, "chat_usage": 0}
    if days is None:
        return removed
    cutoff = clock.utcnow() - timedelta(days=days)
    for model in (models.ChatMessage, models.ChatUsage):
        removed[model.__tablename__] = db.query(model).filter(model.created_at < cutoff).delete(
            synchronize_session=False)
    db.commit()
    return removed


def _summary(removed: dict) -> str:
    return ", ".join(f"{table}: {count}" for table, count in removed.items())


def _clean_unless_running() -> Optional[dict]:
    """``clean`` while holding the lock; None when another worker holds it (SQLite needs no lock)."""
    if database.engine.dialect.name != "postgresql":
        with database.SessionLocal() as db:
            return clean(db)
    with database.engine.connect() as lock:
        if not lock.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": _LOCK_KEY}).scalar():
            return None
        lock.commit()  # the lock belongs to the session, not to the transaction
        try:
            with database.SessionLocal() as db:
                return clean(db)
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _LOCK_KEY})
            lock.commit()


def run_once() -> Optional[dict]:
    """One scheduled run. A failure is logged and never raised: the service goes on."""
    try:
        if settings.chat_retention_days() is None:
            return None
        removed = _clean_unless_running()
    except Exception as exc:  # deliberate: a failed cleanup must not stop the service; it runs again tomorrow
        logger.error("Chat retention failed: %s", describe_error(exc))
        return None
    if removed is not None:
        logger.info("Chat retention removed %s", _summary(removed))
    return removed


async def _run_daily(stop: asyncio.Event) -> None:
    while True:
        await asyncio.to_thread(run_once)  # off the event loop: requests are served meanwhile
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), INTERVAL_SECONDS)
        if stop.is_set():
            return


@asynccontextmanager
async def scheduled():
    """Keep the job running while the service is up; a run in progress finishes before shutdown."""
    stop = asyncio.Event()
    task = asyncio.create_task(_run_daily(stop))
    try:
        yield
    finally:
        stop.set()
        await task


def main() -> None:
    with database.SessionLocal() as db:
        print(_summary(clean(db)))


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    main()
