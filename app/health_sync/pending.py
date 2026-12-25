"""Provider activities with no GymHub workout yet: name resolution, skip rules and time matching."""
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session, joinedload

from .. import clock
from .. import models
from ..health import HealthActivity, HealthProvider


def is_gym_activity(activity: HealthActivity) -> bool:
    """Returns True for Weights activities that map to a Calendar gym session."""
    return "weights" in activity.name.lower()


_RUN_ACTIVITY_TYPE_IDS = {90009, 90013}  # Run, Treadmill Run
_RUN_NAMES = {"run", "running", "outdoor run", "treadmill", "jogging"}


def resolve_activity_name(activity: HealthActivity) -> str:
    """Return a display name, resolving generic health provider types via heuristics.

    Pixel Watch records outdoor runs as 'Workout' (activityTypeId 90013) with
    hasGps=false when using Connected GPS (phone GPS). We detect it by activityTypeId
    or by hasGps being True, so the name stored in DB is 'Run' not 'Workout'.
    """
    name = activity.name or "Actividad de salud"
    type_id = activity.activity_type_id

    if name.lower() in _RUN_NAMES:
        return "Run"
    if name.lower() == "workout" and (activity.has_gps or type_id in _RUN_ACTIVITY_TYPE_IDS):
        return "Run"
    return name


def should_skip_activity(activity: HealthActivity) -> bool:
    """Returns True for activities that should not generate standalone workouts.

    Walk: auto-tracked steps. Weights: synced from Calendar via bulk sync.
    """
    return activity.name.lower() in ("walk", "weights")


def activity_matches_any_workout(activity: HealthActivity, workouts: list) -> bool:
    """Returns True if a health provider activity overlaps an existing DB workout by time.

    Gym (weights): ±3 h window. Cardio: ±2 h window matched by activity name.
    """
    act_name = activity.name
    act_start = activity.start_time
    act_end = act_start + timedelta(milliseconds=activity.duration_ms)

    if is_gym_activity(activity):
        for w in workouts:
            if abs((act_start - w.start_time).total_seconds()) < 10800:
                return True
            mid = w.start_time + (w.end_time - w.start_time) / 2
            if act_start <= mid <= act_end:
                return True
    else:
        resolved_name = resolve_activity_name(activity)
        for w in workouts:
            if abs((act_start - w.start_time).total_seconds()) < 7200:
                fd = w.health_data
                if fd and fd.activity_name:
                    stored = fd.activity_name.lower()
                    if stored in (act_name.lower(), resolved_name.lower()):
                        return True
                elif w.title.lower() in (act_name.lower(), resolved_name.lower()):
                    return True
    return False


def collect_pending_health_activities(
    db: Session,
    provider: HealthProvider,
    user_id: str,
    days: int,
    *,
    strict: bool = False,
    correlation_id: Optional[str] = None,
    processing_failures: Optional[list] = None,
    cutoff: Optional[datetime] = None,
) -> list:
    """Return health provider activities from the last `days` with no matching GymHub workout.

    Mirrors the detection used by sync-health-create-missing but performs no
    writes, so it backs both the create endpoint and a read-only preview.
    """
    activities = provider.list_activities(
        days,
        strict=strict,
        correlation_id=correlation_id,
        processing_failures=processing_failures,
        after=cutoff,
    )
    if not activities:
        return []

    now = clock.utcnow()
    cutoff = cutoff or now - timedelta(days=days)

    existing_log_ids = {
        fd[0]
        for fd in db.query(models.HealthData.provider_log_id)
        .join(models.Workout, models.HealthData.workout_id == models.Workout.id)
        .filter(models.Workout.user_id == user_id)
        .all()
        if fd[0]
    }
    existing = (
        db.query(models.Workout)
        .options(joinedload(models.Workout.health_data))
        .filter(
            models.Workout.user_id == user_id,
            models.Workout.start_time >= cutoff,
            models.Workout.start_time <= now,
        )
        .all()
    )

    pending = []
    for activity in activities:
        if should_skip_activity(activity):
            continue
        if activity.external_id in existing_log_ids:
            continue
        if activity_matches_any_workout(activity, existing):
            continue
        pending.append(activity)
    return pending
