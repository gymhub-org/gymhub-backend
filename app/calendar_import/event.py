"""Import one Google Calendar event into the user's workouts."""
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy.orm import Session

from .. import calendar_utils, models
from .health import apply_parsed_health
from .sets import resolve_set_rows
from ..log_safety import describe_error
from ..services.google_calendar import CalendarWrite

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EventOutcome:
    processed: bool = False  # sets or health data were written
    kept_unchanged: bool = False  # unrecognised lines: the stored sets were kept
    unread_lines: tuple[dict, ...] = ()  # ``{title, date, line}`` of every line not understood


def _utc_naive(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def import_event(
    db: Session,
    user_id: str,
    event: dict,
    *,
    muscle_map: dict[str, models.Muscle],
    locale: str,
    correct_description: Callable[[models.Workout], None],
) -> EventOutcome:
    """Create, update or delete the workout of one event; never commits.

    ``correct_description`` pushes a corrected description to the Calendar (retroactive fix of a stale
    ``Walk`` description); its failures are logged, never raised.
    """
    desc = event.get("description", "")
    event_id = event.get("id")

    if event.get("status") == "cancelled":
        dead = (
            db.query(models.Workout)
            .filter(models.Workout.google_event_id == event_id, models.Workout.user_id == user_id)
            .first()
        )
        if dead:
            db.delete(dead)
        return EventOutcome()

    is_gymhub_tagged = "[GymHub]" in desc or "[gymhub]" in desc.lower()
    has_workout_format = calendar_utils.has_workout_format(db, desc)
    if not is_gymhub_tagged and not has_workout_format:
        return EventOutcome()

    start = event["start"].get("dateTime", event["start"].get("date"))
    end = event["end"].get("dateTime", event["end"].get("date"))
    if not start or not end:
        return EventOutcome()
    start_dt, end_dt = _utc_naive(start), _utc_naive(end)

    workout = (
        db.query(models.Workout)
        .filter(models.Workout.google_event_id == event_id, models.Workout.user_id == user_id)
        .first()
    )
    is_existing_workout = False
    if not workout:
        workout = models.Workout(
            user_id=user_id,
            google_event_id=event_id,
            start_time=start_dt,
            end_time=end_dt,
            title=event.get("summary", "Workout"),
        )
        db.add(workout)
        db.flush()
    else:
        workout.start_time = start_dt
        workout.end_time = end_dt
        # Google omits an empty title: an untitled workout stays untitled.
        workout.title = event.get("summary", "" if workout.title == "" else "Workout")
        is_existing_workout = True

    summary_title = event.get("summary", "Workout")
    sync_result = calendar_utils.parse_calendar_description(desc, db, title=summary_title)
    parsed_health_data = sync_result["health"]
    resolved = resolve_set_rows(db, sync_result["sets"], locale, muscle_map)
    new_set_rows = resolved.rows
    skipped_lines = [*sync_result.get("unread", []), *resolved.skipped]
    skipped_set_lines = len(skipped_lines)

    # The event description is the source of truth only when it is fully understood.
    # An empty/garbled description or lines we could not resolve would otherwise
    # make the rewrite below silently drop sets that are stored in the database.
    keep_existing_sets = is_existing_workout and (skipped_set_lines > 0 or not new_set_rows)
    if is_existing_workout and not keep_existing_sets:
        db.query(models.ExerciseSet).filter(models.ExerciseSet.workout_id == workout.id).delete(
            synchronize_session=False
        )
        db.flush()
    kept_unchanged = False
    if keep_existing_sets:
        kept_set_count = db.query(models.ExerciseSet).filter(models.ExerciseSet.workout_id == workout.id).count()
        if skipped_set_lines > 0 and kept_set_count > 0:
            kept_unchanged = True
            logger.warning(
                "Calendar sync: workout %s kept unchanged, %s unrecognised set line(s)",
                workout.id,
                skipped_set_lines,
            )
        new_set_rows = []
    else:
        kept_set_count = 0
    sets_added_to_workout = 0
    for row in new_set_rows:
        db.add(models.ExerciseSet(workout_id=workout.id, **row))
        sets_added_to_workout += 1
    has_weight_sets = sets_added_to_workout > 0 or kept_set_count > 0

    stale_walk_detected = False
    if parsed_health_data:
        stale_walk_detected = apply_parsed_health(db, workout, parsed_health_data, has_weight_sets)

    # Retroactive Calendar fix: if the Calendar event has a stale "Walk"
    # description but the workout already has provider_log_id in the DB
    # (meaning the bulk sync already matched it to "Weights"), push the
    # corrected description back to Google Calendar.
    if stale_walk_detected and workout.health_data and workout.health_data.provider_log_id:
        try:
            if correct_description(workout) == CalendarWrite.WRITTEN:
                logger.info(
                    "Calendar sync: corrected stale Calendar description for workout %s",
                    workout.id,
                )
        except Exception as cal_err:  # deliberate: best effort: an external failure is logged and must not fail the request
            logger.warning(
                "Calendar sync: failed to correct description for workout %s: %s",
                workout.id,
                describe_error(cal_err),
            )

    return EventOutcome(
        processed=sets_added_to_workout > 0 or bool(parsed_health_data), kept_unchanged=kept_unchanged,
        unread_lines=tuple(
            {"title": workout.title, "date": start_dt.date().isoformat(), "line": line} for line in skipped_lines
        ),
    )
