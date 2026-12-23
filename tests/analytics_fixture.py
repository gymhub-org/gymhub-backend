"""Workouts for the analytics golden tests: legacy rows (``value`` + ``measurement`` only) and new rows."""
from datetime import datetime, timedelta

from app import models


def _workout(db, user, days_ago, title="W"):
    start = (datetime.utcnow() - timedelta(days=days_ago)).replace(hour=10, minute=0, second=0, microsecond=0)
    w = models.Workout(user_id=user.id, title=title, start_time=start, end_time=start + timedelta(hours=1))
    db.add(w)
    db.flush()
    return w


def catalog(db):
    """Two strength muscles, a cardio muscle and four exercises."""
    chest = models.Muscle(name="pecho")
    legs = models.Muscle(name="cuadriceps")
    cardio_muscle = models.Muscle(name="cardio-test", kind="cardio")
    db.add_all([chest, legs, cardio_muscle])
    db.flush()
    ex = {
        "bench": models.Exercise(name="bench", muscle_id=chest.id, tracking_type="weight_reps"),
        "squat": models.Exercise(name="squat", muscle_id=legs.id, tracking_type="weight_reps"),
        "pullup": models.Exercise(name="pullup", muscle_id=chest.id, tracking_type="reps"),
        "plank": models.Exercise(name="plank", muscle_id=chest.id, tracking_type="duration"),
        "run": models.Exercise(name="run", muscle_id=cardio_muscle.id, tracking_type="cardio"),
    }
    db.add_all(ex.values())
    db.commit()
    return ex


def legacy_sets(db, user, ex):
    """Kg-only legacy history, written with the legacy pair alone (the insert hook fills the rest)."""
    rows = [
        (3, "bench", [("40", "kg", True), ("45", "kg", True), ("50", "kg", True)]),
        (3, "squat", [("100", "kg", True), ("100", "kg", True)]),
        (10, "bench", [("60", "kg", False)]),
        (40, "bench", [("55", "kg", True)]),
    ]
    for days_ago, name, sets in rows:
        w = _workout(db, user, days_ago)
        for value, unit, done in sets:
            db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex[name].id, value=value, measurement=unit, is_completed=done))
    db.commit()


def new_sets(db, user, ex):
    """New-shape history: weighted, bodyweight, timed and cardio sets, all completed."""
    w = _workout(db, user, 1)
    for n, (reps, kg) in enumerate([(10, 40.0), (10, 45.0), (8, 40.0)], 1):
        db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex["bench"].id, set_number=n, reps=reps, weight_kg=kg,
                                  value=f"{kg:g}", measurement="kg", is_completed=True))
    db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex["pullup"].id, set_number=1, reps=10, value="10", measurement="reps", is_completed=True))
    for n, secs in enumerate([20.0, 25.0], 1):
        db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex["plank"].id, set_number=n, duration_s=secs, value=f"{secs:g}", measurement="s", is_completed=True))
    db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex["run"].id, set_number=1, duration_s=1800.0, distance_m=5000.0, value="30", measurement="min", is_completed=True))
    db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex["bench"].id, set_number=4, reps=5, weight_kg=60.0, value="60", measurement="kg", is_completed=False))
    db.commit()
