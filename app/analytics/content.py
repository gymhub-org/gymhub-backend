"""Which workouts count in duration averages."""
from sqlalchemy import or_

from .. import models


def has_content():
    """Sets or a measured activity. An empty workout is kept and shown, but adds nothing to averages."""
    return or_(models.Workout.exercise_sets.any(), models.Workout.health_data.has())
