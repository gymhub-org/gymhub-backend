"""Helpers that classify GymHub workouts independently of any health provider."""
from .. import models


def is_weights_workout(workout: models.Workout) -> bool:
    """Return whether a GymHub workout contains non-cardio exercise sets."""
    return any(
        exercise_set.exercise
        and exercise_set.exercise.name.lower() != "cardio"
        for exercise_set in workout.exercise_sets
    )
