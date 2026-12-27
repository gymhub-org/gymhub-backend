"""``DELETE /auth/health?delete_data=...``: what happens to the synced data when disconnecting."""
from datetime import datetime
from unittest.mock import patch

import pytest

from app import models


def _seed(db, email):
    user = db.query(models.User).filter_by(email=email).one()
    start = datetime(2026, 1, 1, 10)
    workout = models.Workout(user_id=user.id, title="Pecho", start_time=start, end_time=datetime(2026, 1, 1, 11))
    workout.health_data = models.HealthData(calories=100)
    db.add_all([
        workout,
        models.SleepLog(user_id=user.id, date="2026-01-01"),
        models.DailyHealth(user_id=user.id, date="2026-01-01"),
        models.WeightLog(user_id=user.id, date="2026-01-01", weight_kg=70),
        models.UserTokens(user_id=user.id, health_refresh_token="ref", health_last_synced_at=start),
    ])
    db.commit()
    return user.id


def _counts(db, user_id):
    db.expire_all()
    workouts = db.query(models.Workout).filter_by(user_id=user_id)
    return {
        "sleep": db.query(models.SleepLog).filter_by(user_id=user_id).count(),
        "daily": db.query(models.DailyHealth).filter_by(user_id=user_id).count(),
        "workout_health": db.query(models.HealthData).filter(
            models.HealthData.workout_id.in_(workouts.with_entities(models.Workout.id))).count(),
        "workouts": workouts.count(),
        "weight": db.query(models.WeightLog).filter_by(user_id=user_id).count(),
    }


KEPT = {"sleep": 1, "daily": 1, "workout_health": 1, "workouts": 1, "weight": 1}


@pytest.mark.anyio
@pytest.mark.parametrize("query", ["", "?delete_data=false"])
async def test_disconnect_keeps_the_data_unless_asked(client, db, auth_headers, query):
    user_id = _seed(db, "user@test.com")

    with patch("app.health.google_health.GoogleHealthProvider.revoke"):
        resp = await client.delete(f"/auth/health{query}", headers=auth_headers)

    assert resp.status_code == 200 and resp.json()["code"] == "HEALTH_DISCONNECTED"
    assert resp.json()["deleted"] == {"sleep_logs": 0, "daily_health": 0, "workout_health_data": 0}
    assert _counts(db, user_id) == KEPT


@pytest.mark.anyio
async def test_disconnect_with_delete_data_removes_only_this_users_health_data(
    client, db, auth_headers, user_b_headers
):
    mine, other = _seed(db, "user@test.com"), _seed(db, "user-b@test.com")

    with patch("app.health.google_health.GoogleHealthProvider.revoke"):
        resp = await client.delete("/auth/health?delete_data=true", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["deleted"] == {"sleep_logs": 1, "daily_health": 1, "workout_health_data": 1}
    assert _counts(db, mine) == {"sleep": 0, "daily": 0, "workout_health": 0, "workouts": 1, "weight": 1}
    assert _counts(db, other) == KEPT
    assert db.query(models.UserTokens).filter_by(user_id=mine).one().health_last_synced_at is None
    status = await client.get("/health/sync-status", headers=auth_headers)
    assert status.json()["has_data"] is False


@pytest.mark.anyio
async def test_disconnect_with_delete_data_validates_input_and_login(client, auth_headers):
    assert (await client.delete("/auth/health?delete_data=maybe", headers=auth_headers)).status_code == 422
    assert (await client.delete("/auth/health?delete_data=true")).status_code == 401
