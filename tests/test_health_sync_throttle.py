"""POST /health/sync skips the Google round trip when the last successful sync is recent."""
from datetime import timedelta
from unittest.mock import patch

import pytest

from app import clock, models

pytestmark = pytest.mark.anyio


@pytest.fixture
def connected(db, auth_headers):
    user = db.query(models.User).filter_by(email="user@test.com").one()
    tokens = models.UserTokens(user_id=user.id, fitbit_access_token="fake", fitbit_refresh_token="fake")
    db.add(tokens)
    db.commit()
    return tokens


def fakes(sleep=5, daily=30):
    return (
        patch("app.routers.health_metrics._sync_sleep_range", return_value=sleep),
        patch("app.routers.health_metrics._sync_daily_range", return_value=daily),
    )


async def test_a_second_sync_right_after_the_first_does_not_fetch(client, auth_headers, connected):
    sleep, daily = fakes()
    with sleep as s, daily as d:
        first = (await client.post("/health/sync", headers=auth_headers)).json()
        second = (await client.post("/health/sync", headers=auth_headers)).json()
    assert (first["sleep_synced"], first["days_synced"]) == (5, 30) and "skipped" not in first
    assert s.call_count == d.call_count == 1  # nothing was fetched the second time
    assert second["skipped"] is True and (second["sleep_synced"], second["days_synced"]) == (0, 0)
    assert second["last_synced_at"] and second["has_data"] is False


async def test_the_skipped_answer_carries_the_stored_status(client, auth_headers, db, connected):
    user_id = connected.user_id
    db.add(models.SleepLog(user_id=user_id, date="2026-12-20", provider="google", external_id="s1"))
    connected.health_last_synced_at = clock.utcnow() - timedelta(minutes=1)
    db.commit()
    body = (await client.post("/health/sync", headers=auth_headers)).json()
    assert body["skipped"] is True and body["last_sleep_date"] == "2026-12-20" and body["has_data"] is True
    assert body["last_sleep_date"] == (await client.get("/health/sync-status", headers=auth_headers)).json()["last_sleep_date"]


async def test_an_old_enough_sync_runs_again(client, auth_headers, db, connected):
    connected.health_last_synced_at = clock.utcnow() - timedelta(minutes=16)
    db.commit()
    sleep, daily = fakes(1, 2)
    with sleep, daily:
        body = (await client.post("/health/sync", headers=auth_headers)).json()
    assert (body["sleep_synced"], body["days_synced"]) == (1, 2) and "skipped" not in body


async def test_full_always_syncs(client, auth_headers, db, connected):
    connected.health_last_synced_at = clock.utcnow()
    db.commit()
    sleep, daily = fakes()
    with sleep as s, daily:
        body = (await client.post("/health/sync?full=true", headers=auth_headers)).json()
    assert s.call_count == 1 and "skipped" not in body


async def test_a_failed_sync_does_not_start_the_wait(client, auth_headers, db, connected):
    with patch("app.routers.health_metrics._sync_sleep_range", side_effect=RuntimeError("google down")), \
         patch("app.routers.health_metrics._sync_daily_range", return_value=3):
        await client.post("/health/sync", headers=auth_headers)
    db.refresh(connected)
    assert connected.health_last_synced_at is None
    sleep, daily = fakes()
    with sleep as s, daily:
        retry = (await client.post("/health/sync", headers=auth_headers)).json()
    assert s.call_count == 1 and "skipped" not in retry


async def test_the_throttle_can_be_switched_off(client, auth_headers, db, connected, monkeypatch):
    monkeypatch.setattr("app.routers.health_metrics.settings.HEALTH_SYNC_MIN_INTERVAL_MINUTES", 0)
    connected.health_last_synced_at = clock.utcnow()
    db.commit()
    sleep, daily = fakes()
    with sleep as s, daily:
        body = (await client.post("/health/sync", headers=auth_headers)).json()
    assert s.call_count == 1 and "skipped" not in body
