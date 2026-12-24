"""record_cardio_set: the one place a health activity becomes a cardio set."""
from datetime import datetime, timedelta

import pytest

from app import models
from app.services.cardio import record_cardio_set

pytestmark = pytest.mark.anyio


@pytest.fixture
async def user(db, auth_headers):
    return db.query(models.User).filter(models.User.email == "user@test.com").first()


@pytest.fixture
def cardio(db):
    muscle = models.Muscle(name="cardio", kind="cardio")
    db.add(muscle)
    db.flush()
    exercise = models.Exercise(name="cardio", muscle_id=muscle.id, tracking_type="cardio")
    db.add(exercise)
    db.commit()
    return exercise


def _workout(db, user, name="Run", duration_ms=3_600_000, distance_km=8.0):
    start = datetime.utcnow() - timedelta(hours=2)
    workout = models.Workout(user_id=user.id, title=name, start_time=start, end_time=start + timedelta(hours=1))
    db.add(workout)
    db.flush()
    health = models.HealthData(
        workout_id=workout.id, activity_name=name, duration_ms=duration_ms, distance_km=distance_km
    )
    db.add(health)
    db.commit()
    return workout, health


def _stored(db, workout):
    return db.query(models.ExerciseSet).filter(models.ExerciseSet.workout_id == workout.id).all()


async def test_records_duration_and_distance(db, user, cardio):
    workout, health = _workout(db, user)
    created = record_cardio_set(db, workout, health)
    db.commit()
    (row,) = _stored(db, workout)
    assert created.id == row.id
    assert (row.exercise_id, row.set_number, row.is_completed) == (cardio.id, 1, True)
    assert (row.duration_s, row.distance_m) == (3600.0, 8000.0)
    assert (row.value, row.measurement) == ("60", "min")
    assert row.reps is None and row.weight_kg is None


async def test_zero_distance_is_not_stored(db, user, cardio):
    workout, health = _workout(db, user, distance_km=0.0)
    record_cardio_set(db, workout, health)
    db.commit()
    assert _stored(db, workout)[0].distance_m is None


async def test_second_call_does_not_add_a_set(db, user, cardio):
    workout, health = _workout(db, user)
    record_cardio_set(db, workout, health)
    db.commit()
    assert record_cardio_set(db, workout, health) is None
    db.commit()
    assert len(_stored(db, workout)) == 1


@pytest.mark.parametrize("name", ["Weights", "Walk", "weights session", "Morning WALK"])
async def test_weights_and_walks_are_not_cardio(db, user, cardio, name):
    workout, health = _workout(db, user, name=name)
    assert record_cardio_set(db, workout, health) is None
    assert _stored(db, workout) == []


async def test_no_duration_no_set(db, user, cardio):
    workout, health = _workout(db, user, duration_ms=0)
    assert record_cardio_set(db, workout, health) is None


@pytest.mark.parametrize("is_root", [0, 1])
async def test_missing_cardio_exercise_is_never_created(db, user, is_root):
    user.is_root = is_root
    db.add(models.Muscle(name="abdomen"))
    workout, health = _workout(db, user)
    assert record_cardio_set(db, workout, health) is None
    assert db.query(models.Exercise).filter(models.Exercise.name == "cardio").count() == 0


async def test_manual_set_and_health_set_are_identical(client, auth_headers, db, user, cardio):
    """A cardio set typed by hand and one recorded from a health activity store the same fields."""
    workout, health = _workout(db, user)
    record_cardio_set(db, workout, health)
    db.commit()
    start = datetime.utcnow().isoformat()
    resp = await client.post(
        "/workouts",
        json={
            "title": "Manual", "start_time": start, "end_time": start,
            "exercise_sets": [{"exercise_id": cardio.id, "duration_s": 3600, "distance_m": 8000, "is_completed": True}],
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    manual = db.query(models.ExerciseSet).filter(models.ExerciseSet.workout_id == resp.json()["id"]).one()
    synced = _stored(db, workout)[0]
    fields = ("exercise_id", "set_number", "reps", "weight_kg", "duration_s", "distance_m", "value", "measurement", "is_completed")
    assert [getattr(manual, f) for f in fields] == [getattr(synced, f) for f in fields]
