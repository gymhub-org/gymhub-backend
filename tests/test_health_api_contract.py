"""The public API contract is provider-neutral: no Fitbit-named field leaks out."""
from datetime import datetime

import pytest

from app import models, schemas


def _workout_with_health_data(db):
    user = db.query(models.User).one()
    workout = models.Workout(user_id=user.id, title="Run", start_time=datetime(2026, 6, 1, 10), end_time=datetime(2026, 6, 1, 11))
    db.add(workout)
    db.flush()
    db.add(
        models.HealthData(
            workout_id=workout.id,
            provider_log_id="LOG-1",
            external_id="LOG-1",
            provider="google",
            calories=300,
            activity_name="Run",
        )
    )
    db.commit()
    return workout


@pytest.mark.anyio
async def test_workout_list_exposes_health_data(client, auth_headers, db):
    _workout_with_health_data(db)

    body = (await client.get("/workouts", headers=auth_headers)).json()[0]

    assert body["health_data"]["health_log_id"] == "LOG-1"
    assert body["health_data"]["calories"] == 300
    assert "fitbit_data" not in body
    assert "fitbit_log_id" not in body["health_data"]


@pytest.mark.anyio
async def test_workout_detail_exposes_health_data(client, auth_headers, db):
    workout = _workout_with_health_data(db)

    body = (await client.get(f"/workouts/{workout.id}", headers=auth_headers)).json()

    assert body["health_data"]["health_log_id"] == "LOG-1"
    assert "fitbit_data" not in body


@pytest.mark.anyio
async def test_workout_without_health_data_is_null(client, auth_headers, db):
    user = db.query(models.User).one()
    db.add(models.Workout(user_id=user.id, title="Push", start_time=datetime(2026, 6, 1, 10), end_time=datetime(2026, 6, 1, 11)))
    db.commit()

    body = (await client.get("/workouts", headers=auth_headers)).json()[0]

    assert body["health_data"] is None
    assert "fitbit_data" not in body


@pytest.mark.anyio
async def test_sleep_log_exposes_health_log_id(client, auth_headers, db):
    user = db.query(models.User).one()
    today = datetime.utcnow().strftime("%Y-%m-%d")
    db.add(models.SleepLog(user_id=user.id, fitbit_log_id="S-1", date=today, is_main_sleep=True))
    db.commit()

    body = (await client.get("/health/sleep", headers=auth_headers)).json()[0]

    assert body["health_log_id"] == "S-1"
    assert "fitbit_log_id" not in body


def test_sync_stages_are_provider_neutral():
    values = {stage.value for stage in schemas.ServerSyncStage}

    assert {"health_auth", "health_api"} <= values
    assert not {"fitbit_auth", "fitbit_api"} & values


@pytest.mark.anyio
async def test_sync_error_response_uses_neutral_stage_and_code(client, auth_headers, db):
    user = db.query(models.User).one()
    workout = models.Workout(user_id=user.id, title="Run", start_time=datetime(2026, 6, 1, 10), end_time=datetime(2026, 6, 1, 11))
    db.add(workout)
    db.commit()

    resp = await client.post(f"/workouts/{workout.id}/sync-health", headers=auth_headers)

    assert resp.status_code == 400
    assert "Fitbit" not in resp.text
