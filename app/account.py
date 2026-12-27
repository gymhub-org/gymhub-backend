"""Deleting an account: what Google holds first (best effort), then every row of the user."""
import logging

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from . import database, models
from .health import get_health_provider
from .services import google_calendar

logger = logging.getLogger(__name__)

# Deleting events stops after this many failures in a row: Google is not answering.
_GIVE_UP_AFTER = 3


def delete_calendar_events(db: Session, user: models.User) -> dict:
    """Delete the Calendar events GymHub created; events that only were imported are never touched."""
    event_ids = [event_id for (event_id,) in db.query(models.Workout.google_event_id).filter(
        models.Workout.user_id == user.id,
        models.Workout.google_event_created.is_(True),
        models.Workout.google_event_id.isnot(None),
    )]
    deleted = 0
    try:
        if event_ids and google_calendar.get_google_credentials(user.tokens, db):
            failures = 0
            for event_id in event_ids:
                if google_calendar.delete_event(db, user.tokens, event_id):
                    deleted, failures = deleted + 1, 0
                else:
                    failures += 1
                    if failures == _GIVE_UP_AFTER:
                        break
    except Exception as error:  # deliberate: deleting the account must not depend on Google
        logger.warning("Calendar events could not be deleted: %s", type(error).__name__)
    return {"deleted": deleted, "not_deleted": len(event_ids) - deleted}


def revoke_google_grants(db: Session, user: models.User) -> None:
    """Revoke the Calendar and Health tokens; a failure is logged and ignored."""
    tokens = user.tokens
    if tokens is None:
        return
    google_calendar.revoke_grant(tokens.google_refresh_token or tokens.google_access_token)
    token = tokens.health_refresh_token or tokens.health_access_token
    if token:
        try:
            get_health_provider(db, tokens, "google").revoke(token)
        except Exception as error:  # deliberate: deleting the account must not depend on Google
            logger.warning("Google Health token revocation failed: %s", type(error).__name__)


def delete_rows(db: Session, user_id: str) -> None:
    """Delete every row that belongs to the user and clear the other references to them.

    Follows the ``ON DELETE`` rules of the models, so a new table is covered by declaring its foreign
    key, and does not rely on the database enforcing them (SQLite does not).
    """
    users = models.User.__table__
    owned = {users: users.c.id == user_id}
    cleared = []
    for table in database.Base.metadata.sorted_tables:  # parents before children
        for key in table.foreign_keys:
            parent = key.column.table
            if parent not in owned:
                continue
            condition = key.parent.in_(select(key.column).where(owned[parent]))
            if key.ondelete == "CASCADE":
                owned[table] = or_(owned[table], condition) if table in owned else condition
            elif key.ondelete == "SET NULL":
                cleared.append((table, key.parent, condition))
    for table, column, condition in cleared:
        db.execute(update(table).where(condition).values({column.name: None}))
    for table in reversed(database.Base.metadata.sorted_tables):
        if table in owned:
            db.execute(delete(table).where(owned[table]))
    db.commit()
