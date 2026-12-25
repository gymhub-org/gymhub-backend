"""``Workout.kind`` tells clients how to render a workout, so they never guess from a provider name."""
from datetime import timedelta

import pytest

from app import schemas
from app.clock import utcnow


def _exercise(tracking_type: str) -> dict:
    return {"id": "ex", "name": "ex", "muscle_id": "mu", "tracking_type": tracking_type}


def _set(tracking_type: str) -> dict:
    return {
        "id": "s",
        "exercise_id": "ex",
        "value": "10",
        "measurement": "reps",
        "exercise": _exercise(tracking_type),
    }


def _workout(*, days=-1, sets=(), activity=None) -> schemas.Workout:
    start = utcnow() + timedelta(days=days)
    health = None if activity is None else {"id": "h", "workout_id": "w", "activity_name": activity}
    return schemas.Workout.model_validate({
        "id": "w",
        "user_id": "u",
        "title": "t",
        "start_time": start,
        "end_time": start + timedelta(hours=1),
        "exercise_sets": list(sets),
        "health_data": health,
    })


def test_future_workout_is_planned_whatever_it_holds():
    assert _workout(days=1, sets=[_set("weight_reps")], activity="Run").kind == "planned"


@pytest.mark.parametrize("activity", ["Unknown", "Weights", "Strength Training", "Weightlifting", "Walk", ""])
def test_strength_activity_names_without_sets_are_strength(activity):
    assert _workout(activity=activity).kind == "strength"


def test_strength_sets_win_over_the_activity_name():
    assert _workout(sets=[_set("weight_reps")], activity="Run").kind == "strength"


def test_strength_sets_win_over_a_cardio_set_in_the_same_session():
    assert _workout(sets=[_set("cardio"), _set("reps")]).kind == "strength"


def test_only_cardio_sets_is_cardio():
    assert _workout(sets=[_set("cardio")]).kind == "cardio"


def test_cardio_activity_without_sets_is_cardio():
    assert _workout(activity="Run").kind == "cardio"


def test_past_workout_without_sets_or_health_is_strength():
    assert _workout().kind == "strength"


@pytest.mark.anyio
async def test_list_workouts_returns_kind(client, auth_headers, sample_exercise):
    created = await client.post(
        "/workouts",
        headers=auth_headers,
        json={
            "title": "Pecho",
            "start_time": "2026-05-01T10:00:00",
            "end_time": "2026-05-01T11:00:00",
            "exercise_sets": [{"exercise_id": sample_exercise.id, "value": "50", "measurement": "kg"}],
        },
    )
    assert created.json()["kind"] == "strength"
    listed = await client.get("/workouts", headers=auth_headers)
    assert [w["kind"] for w in listed.json()] == ["strength"]
