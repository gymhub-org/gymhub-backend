"""Health values in Calendar events: who opted in, and removing what was already written."""
import logging
import re
from typing import Optional

from googleapiclient.discovery import build
from sqlalchemy.orm import Session

from .. import calendar_utils, models
from ..calendar_import.health import apply_parsed_health
from .google_calendar import get_google_credentials

logger = logging.getLogger(__name__)

_MARKERS = ("[Health]", "[Fitbit]", "[Fitbit Metrics]")
_VALUE_LINE = re.compile(r"^\s*(Calorias|FC Media|Duracion|Actividad|AZM Fat Burn|AZM Cardio|AZM Peak|Distancia):")


def strip_health_block(description: str) -> str:
    """``description`` without the health block; anything else, the user's own notes included, stays."""
    kept, inside = [], False
    for line in re.sub(r"<br\s*/?>", "\n", description).split("\n"):
        if line.strip() in _MARKERS:
            inside = True
        elif not (inside and _VALUE_LINE.match(line)):
            kept.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _keep_values(db: Session, workout: models.Workout, description: str) -> None:
    """Store what only the event has, before the block leaves it. Stored values are never replaced."""
    values = calendar_utils.parse_calendar_description(description, db, title=workout.title)["health"] or {}
    # The import does not read the distance, so it may exist nowhere else.
    distance = re.search(r"Distancia:\s*(\d+(?:\.\d+)?)", description)
    if distance:
        values["distance_km"] = float(distance.group(1))
    stored = workout.health_data
    if stored:
        for name, value in values.items():
            if not getattr(stored, name):
                setattr(stored, name, value)
    elif values:
        apply_parsed_health(db, workout, values, bool(workout.exercise_sets))


def clean_events(db: Session, user: models.User, *, dry_run: bool, limit: int, after: Optional[str]) -> Optional[dict]:
    """Remove the health block from the next ``limit`` events of the user's workouts.

    Returns None without Calendar access. Values only present in the event are stored before removal.
    """
    credentials = get_google_credentials(user.tokens, db)
    if not credentials:
        return None
    query = db.query(models.Workout).filter(
        models.Workout.user_id == user.id, models.Workout.google_event_id.isnot(None))
    if after:
        query = query.filter(models.Workout.id > after)
    workouts = query.order_by(models.Workout.id).limit(limit + 1).all()
    batch = workouts[:limit]

    service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
    calendar_id = user.tokens.selected_calendar_id or "primary"
    found = cleaned = failed = 0
    for workout in batch:
        try:
            event = service.events().get(calendarId=calendar_id, eventId=workout.google_event_id).execute()
            description = event.get("description", "")
            if not any(marker in description for marker in _MARKERS):
                continue
            found += 1
            if dry_run:
                continue
            _keep_values(db, workout, description)
            db.commit()
            service.events().patch(
                calendarId=calendar_id, eventId=workout.google_event_id,
                body={"description": strip_health_block(description)},
            ).execute()
            cleaned += 1
        except Exception as error:  # deliberate: one unreadable event must not stop the batch
            db.rollback()
            failed += 1
            logger.warning("Calendar health cleanup failed for workout %s: %s", workout.id, type(error).__name__)
    return {
        "dry_run": dry_run, "checked": len(batch), "found": found, "cleaned": cleaned, "failed": failed,
        "next_cursor": batch[-1].id if len(workouts) > limit else None,
    }
