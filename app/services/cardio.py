"""Turn a health activity into the cardio set of its workout.

The ``cardio`` muscle and exercise are guaranteed by the catalog migration, so this never
creates catalog rows: when the exercise is missing the workout simply gets no cardio set.
"""
import logging
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from .. import models
from ..set_model import legacy_pair

logger = logging.getLogger(__name__)

CARDIO_EXERCISE_NAME = "cardio"
_NOT_CARDIO = ("weights", "walk")  # activity-name fragments that are not cardio sessions


def record_cardio_set(
    db: Session, workout: models.Workout, health: models.HealthData
) -> Optional[models.ExerciseSet]:
    """Add one completed cardio set (duration and distance) to ``workout`` from ``health``.

    Returns the new set, or ``None`` when nothing was added: the activity is weights or a walk,
    it has no duration, the workout already has a cardio set, or the cardio exercise is missing.
    The caller commits.
    """
    name = (health.activity_name or "").lower()
    if any(fragment in name for fragment in _NOT_CARDIO) or not health.duration_ms or health.duration_ms <= 0:
        return None
    # Found by slug: the owner mapping renames it "Cardio", the slug stays "cardio". The name
    # still matches a database whose slugs are not backfilled yet.
    exercise = (
        db.query(models.Exercise)
        .filter(or_(models.Exercise.slug == CARDIO_EXERCISE_NAME, models.Exercise.name == CARDIO_EXERCISE_NAME))
        .first()
    )
    if exercise is None:
        logger.warning("No %r exercise: skipping the cardio set of workout %s", CARDIO_EXERCISE_NAME, workout.id)
        return None
    already = (
        db.query(models.ExerciseSet.id)
        .filter(models.ExerciseSet.workout_id == workout.id, models.ExerciseSet.exercise_id == exercise.id)
        .first()
    )
    if already:
        return None

    duration_s = health.duration_ms / 1000
    distance_m = health.distance_km * 1000 if health.distance_km and health.distance_km > 0 else None
    value, measurement = legacy_pair("cardio", duration_s=duration_s, distance_m=distance_m)
    cardio_set = models.ExerciseSet(
        workout_id=workout.id,
        exercise_id=exercise.id,
        set_number=1,
        duration_s=duration_s,
        distance_m=distance_m,
        value=value,
        measurement=measurement,
        is_completed=True,
    )
    db.add(cardio_set)
    return cardio_set
