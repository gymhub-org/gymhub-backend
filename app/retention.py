"""Delete data past its retention period: ``python -m app.retention``.

Nothing is deleted until a period is configured. Run it from one scheduler only; running it again
changes nothing. It prints how many rows it removed.
"""
from datetime import timedelta

from sqlalchemy.orm import Session

from . import clock, database, models
from .config import settings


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


def main() -> None:
    with database.SessionLocal() as db:
        print(", ".join(f"{table}: {count}" for table, count in clean(db).items()))


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    main()
