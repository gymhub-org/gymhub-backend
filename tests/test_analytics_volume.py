"""One legacy estimate for every chart, and no planned workout in any of them."""
from datetime import timedelta

import pytest

from app import clock, models


def _workout(db, exercise, sets, when):
    user = db.query(models.User).filter(models.User.email == "user@test.com").one()
    workout = models.Workout(user_id=user.id, title="Pecho", start_time=when, end_time=when + timedelta(hours=1))
    workout.exercise_sets = [models.ExerciseSet(exercise_id=exercise.id, **values) for values in sets]
    db.add(workout)
    db.commit()


def _legacy(weight):
    return {"value": str(weight), "measurement": "kg", "weight_kg": weight, "is_completed": True}


@pytest.mark.anyio
async def test_totals_trend_and_muscle_balance_agree_on_legacy_sets(client, db, auth_headers, sample_exercise):
    _workout(db, sample_exercise, [_legacy(50)] * 3, clock.utcnow() - timedelta(days=1))

    summary = await client.get("/analytics/summary", headers=auth_headers)
    trend = await client.get("/analytics/volume-trend", headers=auth_headers)
    balance = await client.get("/analytics/muscle-balance", headers=auth_headers)

    assert [point["volume"] for point in trend.json()] == [200.0]
    assert [(point["volume"], point["sets"]) for point in balance.json()] == [(200.0, 3)]
    assert summary.json()["total_volume_kg"] == 200.0


@pytest.mark.anyio
@pytest.mark.parametrize("path", [
    "frequency", "workout-frequency", "volume-trend", "muscle-balance", "session-durations", "exercise-history/{id}",
])
async def test_a_planned_workout_is_not_in_any_chart(client, db, auth_headers, sample_exercise, path):
    url = "/analytics/" + path.format(id=sample_exercise.id)
    empty = await client.get(url, headers=auth_headers)

    planned = {"value": "40", "measurement": "kg", "reps": 8, "weight_kg": 40, "is_completed": False}
    _workout(db, sample_exercise, [planned, {**_legacy(40), "is_completed": False}], clock.utcnow() + timedelta(days=2))
    resp = await client.get(url, headers=auth_headers)

    assert resp.status_code == 200 and resp.json() == empty.json()
