"""The aggregated queries return what the Python loops they replaced returned (the loops are kept here as the reference)."""
import random
from datetime import timedelta

import pytest
from sqlalchemy import event

from app import clock, models, set_metrics
from app.analytics import charts
from app.analytics.summary import _compute_prs, parse_exercise_value

pytestmark = pytest.mark.anyio


@pytest.fixture
def lifter(db):
    user = models.User(email="lift@test.com", name="L")
    db.add(user)
    chest = models.Muscle(name="pecho")
    legs = models.Muscle(name="cuadriceps")
    db.add_all([chest, legs])
    db.flush()
    kinds = ["weight_reps", "weight_duration", "reps", "duration", "cardio", None]
    exercises = [models.Exercise(name=f"ex{i}", muscle_id=(chest if i % 2 else legs).id, tracking_type=k)
                 for i, k in enumerate(kinds)]
    db.add_all(exercises)
    db.flush()
    rng = random.Random(7)
    now = clock.utcnow()
    for day in range(1, 160, 3):
        workout = models.Workout(user_id=user.id, title="w", start_time=now - timedelta(days=day, hours=1),
                                 end_time=now - timedelta(days=day))
        db.add(workout)
        db.flush()
        for ex in rng.sample(exercises, 3):
            for n in range(1, 4):
                weight = rng.choice([0, 20, 40, 42.5, 60, 60])
                db.add(models.ExerciseSet(
                    workout_id=workout.id, exercise_id=ex.id, set_number=n, value=str(weight), measurement="kg",
                    is_completed=True, reps=rng.choice([None, 0, 8, 12]), weight_kg=weight or None,
                    duration_s=rng.choice([None, 0, 30, 45.5, 1800])))
    record = models.Workout(user_id=user.id, title="pr", start_time=now - timedelta(days=2, hours=1),
                            end_time=now - timedelta(days=2))
    db.add(record)
    db.flush()
    db.add(models.ExerciseSet(workout_id=record.id, exercise_id=exercises[0].id, set_number=1, value="200",
                              measurement="kg", is_completed=True, weight_kg=200))
    db.commit()
    return user


def reference_max_lifts(db, user_id):
    """The loop max_lifts used before: every set of the user in Python."""
    now = clock.utcnow()
    since = now - timedelta(days=60)
    rows = (
        db.query(models.Exercise.id, models.Exercise.tracking_type, models.ExerciseSet.weight_kg,
                 models.ExerciseSet.reps, models.ExerciseSet.duration_s, models.Workout.start_time)
        .join(models.ExerciseSet, models.Exercise.id == models.ExerciseSet.exercise_id)
        .join(models.Workout, models.ExerciseSet.workout_id == models.Workout.id)
        .filter(models.Workout.user_id == user_id, models.Workout.start_time <= now).all()
    )
    recent, alltime = {}, {}
    for ex_id, kind, weight, reps, duration, start in sorted(rows, key=lambda r: r[5]):
        column, unit = set_metrics.metric_for(kind)
        value = {"weight_kg": weight, "reps": reps, "duration_s": duration}[column]
        if not value:
            continue
        value = float(value)
        if ex_id not in alltime or value > alltime[ex_id][0]:
            alltime[ex_id] = (value, unit, column, start)
        if start >= since and (ex_id not in recent or value > recent[ex_id][0]):
            recent[ex_id] = (value, unit, column, start)
    return {**alltime, **recent}


def test_max_lifts_match_the_python_loop_for_every_tracking_type(db, lifter):
    expected = reference_max_lifts(db, lifter.id)
    got = {r["exercise_id"]: r for r in charts.max_lifts(db, lifter.id, "en")}
    assert got.keys() == expected.keys() and len(got) >= 4
    for ex_id, (value, unit, column, start) in expected.items():
        assert (got[ex_id]["max_value"], got[ex_id]["measurement"], got[ex_id]["metric"]) == (value, unit, column)
        assert got[ex_id]["date"] == start  # the first day the maximum was reached


def test_max_lifts_use_the_recent_maximum_and_fall_back_to_the_all_time_one(db):
    user = models.User(email="m@test.com", name="M")
    muscle = models.Muscle(name="pecho")
    db.add_all([user, muscle])
    db.flush()
    old_only = models.Exercise(name="old only", muscle_id=muscle.id, tracking_type="weight_reps")
    both = models.Exercise(name="both", muscle_id=muscle.id, tracking_type="weight_reps")
    db.add_all([old_only, both])
    db.flush()
    now = clock.utcnow()

    def add(ex, days, kg):
        w = models.Workout(user_id=user.id, title="w", start_time=now - timedelta(days=days),
                           end_time=now - timedelta(days=days))
        db.add(w)
        db.flush()
        db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex.id, value=str(kg), measurement="kg",
                                  weight_kg=kg, reps=5, set_number=1))

    add(old_only, 200, 100)
    add(both, 200, 120)
    add(both, 10, 80)
    db.commit()
    got = {r["exercise_name"]: r["max_value"] for r in charts.max_lifts(db, user.id, "en")}
    assert got == {"old only": 100.0, "both": 80.0}


def test_max_lifts_with_days_list_only_the_exercises_trained_in_that_window(db):
    user = models.User(email="p@test.com", name="P")
    muscle = models.Muscle(name="pecho")
    db.add_all([user, muscle])
    db.flush()
    old_only = models.Exercise(name="old only", muscle_id=muscle.id, tracking_type="weight_reps")
    both = models.Exercise(name="both", muscle_id=muscle.id, tracking_type="weight_reps")
    db.add_all([old_only, both])
    db.flush()
    now = clock.utcnow()

    def add(ex, days, kg):
        w = models.Workout(user_id=user.id, title="w", start_time=now - timedelta(days=days),
                           end_time=now - timedelta(days=days))
        db.add(w)
        db.flush()
        db.add(models.ExerciseSet(workout_id=w.id, exercise_id=ex.id, value=str(kg), measurement="kg",
                                  weight_kg=kg, reps=5, set_number=1))

    add(old_only, 200, 100)
    add(both, 200, 120)
    add(both, 10, 80)
    db.commit()

    def listed(days):
        return {r["exercise_name"]: r["max_value"] for r in charts.max_lifts(db, user.id, "en", days)}

    assert listed(30) == {"both": 80.0}  # no all-time fallback: the picker offers what has sessions
    assert listed(365) == {"old only": 100.0, "both": 120.0}  # the max inside the window
    assert listed(5) == {}


def reference_prs(db, user_id, start, end):
    def maxima(query):
        out = {}
        for ex_id, val in query:
            v = parse_exercise_value(val)
            if v > 0:
                out[ex_id] = max(out.get(ex_id, 0.0), v)
        return out

    base = db.query(models.ExerciseSet.exercise_id, models.ExerciseSet.value).join(
        models.Workout, models.ExerciseSet.workout_id == models.Workout.id).filter(
        models.Workout.user_id == user_id, models.ExerciseSet.value != "")
    period = maxima(base.filter(models.Workout.start_time >= start, models.Workout.start_time < end).all())
    before = maxima(base.filter(models.Workout.start_time < start).all())
    return sum(1 for ex, v in period.items() if v > before.get(ex, 0.0))


def test_prs_match_the_python_loop_over_many_windows(db, lifter):
    now = clock.utcnow()
    for days in (7, 30, 90, 400):
        start, end = now - timedelta(days=days), now
        assert _compute_prs(db, lifter.id, start, end) == reference_prs(db, lifter.id, start, end)
    assert _compute_prs(db, lifter.id, now - timedelta(days=30), now) > 0


async def test_listing_the_exercises_does_not_query_the_muscle_per_exercise(client, auth_headers, db, lifter):
    statements = []

    def count(conn, cursor, statement, *_a):
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", count)
    try:
        resp = await client.get("/exercises", headers=auth_headers)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert resp.status_code == 200 and len(resp.json()) == 6
    assert not [s for s in statements if "FROM muscles" in s and "JOIN" not in s]
