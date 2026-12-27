"""Workouts without a title or without sets are kept and shown; they add nothing to volume or averages."""
from datetime import timedelta

import pytest

from app import clock, models
from app.calendar_import.event import import_event


def _payload(title="", hours=1, sets=()):
    start = (clock.utcnow() - timedelta(days=1)).replace(microsecond=0)
    return {"title": title, "start_time": start.isoformat(), "end_time": (start + timedelta(hours=hours)).isoformat(),
            "exercise_sets": list(sets)}


@pytest.mark.anyio
async def test_an_empty_workout_is_accepted_shown_and_kept_on_update(client, auth_headers):
    created = await client.post("/workouts", json=_payload(), headers=auth_headers)
    updated = await client.put(f"/workouts/{created.json()['id']}", json=_payload(), headers=auth_headers)
    listed = await client.get("/workouts", headers=auth_headers)

    assert created.status_code == updated.status_code == 200
    assert [(w["title"], w["exercise_sets"]) for w in listed.json()] == [("", [])]


@pytest.mark.anyio
async def test_an_empty_workout_adds_nothing_to_volume_or_averages(client, auth_headers, sample_exercise):
    real = [{"exercise_id": sample_exercise.id, "reps": 10, "weight_kg": 50, "is_completed": True}]
    await client.post("/workouts", json=_payload("Pecho", 1, real), headers=auth_headers)
    await client.post("/workouts", json=_payload("", 3), headers=auth_headers)

    summary = (await client.get("/analytics/summary", headers=auth_headers)).json()
    durations = (await client.get("/analytics/session-durations", headers=auth_headers)).json()
    trend = (await client.get("/analytics/volume-trend", headers=auth_headers)).json()

    assert (summary["total_volume_kg"], summary["avg_duration_min"], summary["total_sets"]) == (500.0, 60.0, 1)
    assert [point["duration_min"] for point in durations] == [60.0]
    assert [point["volume"] for point in trend] == [500.0]
    assert summary["workout_count"] == 2  # it is shown, so it is counted


@pytest.mark.anyio
async def test_a_measured_session_without_sets_still_counts_in_the_duration_average(client, db, auth_headers):
    created = await client.post("/workouts", json=_payload("Gym", 2), headers=auth_headers)
    db.add(models.HealthData(workout_id=created.json()["id"], duration_ms=30 * 60_000))
    db.commit()

    summary = (await client.get("/analytics/summary", headers=auth_headers)).json()

    assert summary["avg_duration_min"] == 30.0


@pytest.mark.anyio
@pytest.mark.parametrize(("stored", "expected"), [("", ""), ("Pecho", "Workout")])
async def test_a_calendar_event_without_a_title_does_not_name_an_untitled_workout(db, auth_headers, stored, expected):
    user = db.query(models.User).filter(models.User.email == "user@test.com").one()
    start = clock.utcnow().replace(microsecond=0)
    db.add(models.Workout(user_id=user.id, title=stored, start_time=start, end_time=start, google_event_id="evt"))
    db.commit()
    event = {"id": "evt", "description": "[GymHub]", "start": {"dateTime": start.isoformat() + "Z"},
             "end": {"dateTime": start.isoformat() + "Z"}}

    import_event(db, user.id, event, muscle_map={}, locale="es", correct_description=lambda workout: None)
    db.commit()

    assert [w.title for w in db.query(models.Workout)] == [expected]
