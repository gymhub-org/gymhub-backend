"""Create a workout for every pending provider activity (the use case behind ``POST /workouts/sync-health-create-missing``)."""
from datetime import timedelta

from sqlalchemy.orm import Session

from .. import models
from ..health import HealthActivity, HealthProvider, HealthProviderError
from ..health.storage import store_activity
from ..services.cardio import record_cardio_set
from .bulk import resolve_has_gps
from .pending import resolve_activity_name


class CreateMissingFailure(Exception):
    """Saving the new workouts failed; the session was rolled back."""

    def __init__(self, exception_type: str):
        super().__init__("HEALTH_PERSISTENCE_FAILED")
        self.exception_type = exception_type


def create_missing_workouts(
    db: Session, user_id: str, provider: HealthProvider, pending: list[HealthActivity]
) -> list[dict]:
    """Create one workout (with its health data and cardio set) per activity and commit.

    Returns ``[{"activity_name", "date"}]`` in creation order. A failed GPS probe only clears the
    GPS flag. Raises ``CreateMissingFailure`` after a rollback when saving fails.
    """
    prepared = []
    for activity in pending:
        try:
            has_gps = resolve_has_gps(provider, activity)
        except HealthProviderError:
            has_gps = False
        prepared.append((activity, resolve_activity_name(activity), has_gps))

    created: list[dict] = []
    try:
        for activity, activity_name, has_gps in prepared:
            act_start = activity.start_time
            workout = models.Workout(
                user_id=user_id,
                start_time=act_start,
                end_time=act_start + timedelta(milliseconds=activity.duration_ms),
                title=activity_name,
            )
            db.add(workout)
            db.flush()
            health_data = models.FitbitData(workout_id=workout.id)
            store_activity(health_data, activity, provider.name, activity.external_id)
            health_data.activity_name = activity_name
            health_data.has_gps = has_gps
            db.add(health_data)
            workout.fitbit_data = health_data
            record_cardio_set(db, workout, health_data)
            created.append({"activity_name": activity_name, "date": act_start.strftime("%Y-%m-%d %H:%M")})
        db.flush()
        db.commit()
    except Exception as error:  # deliberate: rollback, then re-raise or map to a typed failure: any error must leave the session clean
        db.rollback()
        raise CreateMissingFailure(type(error).__name__) from None
    return created
