"""Delete the local workouts whose Calendar event Google confirms is gone."""
import logging
from datetime import datetime

from googleapiclient.errors import HttpError
from sqlalchemy.orm import Session

from .. import models

logger = logging.getLogger(__name__)


def event_is_gone(service, calendar_id: str, event_id: str) -> bool:
    """Return True only when Google confirms the event no longer exists.

    A 404/410 answer or a ``cancelled`` tombstone counts as gone. Any other outcome
    (event still alive, quota/auth/server errors, timeouts) is inconclusive, so the
    caller must keep the local data.
    """
    try:
        event = service.events().get(calendarId=calendar_id, eventId=event_id).execute()
    except HttpError as e:
        return getattr(e.resp, "status", None) in (404, 410)
    except Exception:  # deliberate: inconclusive answer: keep the local data
        logger.warning("Calendar sync: could not confirm deletion of event %s", event_id)
        return False
    return isinstance(event, dict) and event.get("status") == "cancelled"


def prune_missing(
    db: Session, service, calendar_id: str, user_id: str, window_start: datetime, seen_event_ids: set
) -> int:
    """After a full read: delete the user's workouts of the window whose event was not listed, if confirmed gone."""
    deleted = 0
    local_workouts = (
        db.query(models.Workout)
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.google_event_id.isnot(None),
            models.Workout.start_time >= window_start,
        )
        .all()
    )
    for lw in local_workouts:
        if lw.google_event_id in seen_event_ids:
            continue
        # Absence from the listing is not proof of deletion (empty answer, wrong
        # calendar, partial result): only delete what Google confirms is gone.
        if event_is_gone(service, calendar_id, lw.google_event_id):
            db.delete(lw)
            deleted += 1
    return deleted
