"""Workout create / update / delete / list, without HTTP or Google.

The router owns the request, the locale and the Google Calendar calls (it passes them in or does
them around these functions); this module owns what a stored workout is.
"""
import logging
from datetime import datetime
from typing import List, Optional

from sqlalchemy.orm import Session, joinedload

from .. import consents, models, schemas
from ..health import get_health_provider
from ..health.storage import get_or_create_health_data, store_activity
from ..health.workouts import is_weights_workout
from ..services.cardio import record_cardio_set
from ..set_model import set_rows
from ..log_safety import describe_error

logger = logging.getLogger(__name__)


class WorkoutRequestError(Exception):
    """The request cannot be applied (unknown workout or exercise, a set that does not fit)."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def require_existing_exercises(db: Session, sets) -> dict:
    """404 when any set references an exercise that is not in the catalog.

    Without this check SQLite stores dangling references and PostgreSQL answers with an
    IntegrityError (500) after the workout row was already flushed.
    """
    wanted = {es.exercise_id for es in sets}
    if not wanted:
        return {}
    found = {e.id: e for e in db.query(models.Exercise).filter(models.Exercise.id.in_(wanted)).all()}
    missing = sorted(wanted - set(found))
    if missing:
        raise WorkoutRequestError(404, f"Exercise not found: {', '.join(missing)}")
    return found


def build_set_rows(db: Session, sets) -> List[dict]:
    """Rows to store for the sets of a request, validated against each exercise's tracking type.

    Raises 404 for an unknown exercise and 422 for a set that does not fit its exercise. Nothing is
    written here, so a failing request leaves the stored sets untouched. ``set_number`` counts
    from 1 per exercise in payload order.
    """
    exercises = require_existing_exercises(db, sets)
    rows: List[dict] = []
    counters: dict = {}
    for index, es in enumerate(sets):
        try:
            made = set_rows(es, exercises[es.exercise_id].tracking_type)
        except ValueError as exc:
            raise WorkoutRequestError(422, f"Set {index + 1}: {exc}")
        for row in made:
            counters[es.exercise_id] = counters.get(es.exercise_id, 0) + 1
            rows.append({**row, "set_number": counters[es.exercise_id]})
    return rows


def find_workout(db: Session, user_id: str, workout_id: str) -> models.Workout:
    """The user's workout, else a 404 ``WorkoutRequestError``."""
    workout = (
        db.query(models.Workout)
        .filter(models.Workout.id == workout_id, models.Workout.user_id == user_id)
        .first()
    )
    if not workout:
        raise WorkoutRequestError(404, "Workout not found")
    return workout


def list_workouts(
    db: Session, user_id: str, start_date: Optional[datetime] = None, end_date: Optional[datetime] = None
) -> List[models.Workout]:
    """The user's workouts, newest first, with sets, exercises, muscles and health data loaded."""
    query = (
        db.query(models.Workout)
        .options(
            joinedload(models.Workout.exercise_sets)
            .joinedload(models.ExerciseSet.exercise)
            .joinedload(models.Exercise.muscle),
            joinedload(models.Workout.health_data),
        )
        .filter(models.Workout.user_id == user_id)
    )
    if start_date:
        query = query.filter(models.Workout.start_time >= start_date)
    if end_date:
        query = query.filter(models.Workout.start_time <= end_date)
    return query.order_by(models.Workout.start_time.desc()).all()


def create_workout(db: Session, user_id: str, data: schemas.WorkoutCreate) -> models.Workout:
    """Store a workout with its sets and commit."""
    rows = build_set_rows(db, data.exercise_sets)
    workout = models.Workout(
        user_id=user_id, start_time=data.start_time, end_time=data.end_time, title=data.title,
        notes=data.notes,
    )
    db.add(workout)
    db.flush()
    for row in rows:
        db.add(models.ExerciseSet(workout_id=workout.id, **row))
    db.commit()
    db.refresh(workout)
    return workout


def replace_workout(
    db: Session,
    workout: models.Workout,
    data: schemas.WorkoutUpdate,
    user_tokens: Optional[models.UserTokens],
) -> None:
    """Overwrite the workout's times, title and sets, then try to match its health activity.

    Flushes only; the caller commits. Validation happens before anything is written.
    """
    rows = build_set_rows(db, data.exercise_sets)
    workout.start_time = data.start_time
    workout.end_time = data.end_time
    workout.title = data.title
    if "notes" in data.model_fields_set:
        workout.notes = data.notes

    db.query(models.ExerciseSet).filter(models.ExerciseSet.workout_id == workout.id).delete(
        synchronize_session=False
    )
    db.flush()
    for row in rows:
        db.add(models.ExerciseSet(workout_id=workout.id, **row))
    db.flush()
    db.refresh(workout)
    _auto_sync_health(db, workout, user_tokens)


def reschedule_workout(
    db: Session,
    workout: models.Workout,
    data: schemas.WorkoutTimeUpdate,
    user_tokens: Optional[models.UserTokens],
) -> None:
    """Change only the workout's times, then try to match its health activity.

    Flushes only; the caller commits.
    """
    workout.start_time = data.start_time
    workout.end_time = data.end_time
    db.flush()
    _auto_sync_health(db, workout, user_tokens)


def _auto_sync_health(db: Session, workout: models.Workout, user_tokens: Optional[models.UserTokens]) -> None:
    """Match the workout with a health activity when a provider is connected and the user consents (best effort)."""
    if not consents.has_consent(db, workout.user_id, consents.HEALTH_SYNC):
        return
    requires_weights_activity = is_weights_workout(workout)
    provider = get_health_provider(db, user_tokens) if user_tokens else None
    if provider is None or not provider.is_connected():
        return
    try:
        activity = provider.find_activity(
            workout.start_time,
            workout.end_time,
            required_activity_name="weights" if requires_weights_activity else None,
        )
        if activity:
            health_data = get_or_create_health_data(db, workout.id)

            log_id = activity.external_id or None
            store_activity(health_data, activity, provider.name, log_id)
            health_data.activity_name = activity.name or "Unknown"
            # Probe the route for GPS positions — the list `hasGps` flag is
            # unreliable for Connected GPS (phone-paired) run activities.
            health_data.has_gps = provider.has_gps(log_id) if log_id else False

            db.flush()
            workout.health_data = health_data

            record_cardio_set(db, workout, health_data)
    except Exception as e:  # deliberate: a failed health lookup must not fail saving the workout
        logger.warning("Auto-sync health error: %s", describe_error(e))
