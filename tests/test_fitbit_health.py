"""Tests for fitbit_health.py — helper functions and route endpoints."""
import uuid
from datetime import datetime
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app import models
from app.health import LegacyFitbitProvider, SleepSession
from app.routers.fitbit_health import (
    _apply_upsert,
    _determine_sync_range,
    _last_synced_date,
    _upsert_sleep,
)


# ---------------------------------------------------------------------------
# Shared in-memory DB for pure-function tests
# ---------------------------------------------------------------------------

def _make_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    return Session()


def _new_user(db):
    user = models.User(id=str(uuid.uuid4()), email=f"fitbit{uuid.uuid4().hex[:6]}@test.com", name="FitbitUser")
    db.add(user)
    db.commit()
    return user


# ---------------------------------------------------------------------------
# _apply_upsert
# ---------------------------------------------------------------------------

def test_apply_upsert_inserts():
    db = _make_db()
    user = _new_user(db)
    _apply_upsert(db, None, models.DailyHealth, {
        "user_id": user.id, "date": "2026-05-01",
        "steps": 8000, "calories_out": 500,
    })
    db.commit()
    entry = db.query(models.DailyHealth).filter(models.DailyHealth.user_id == user.id).first()
    assert entry is not None
    assert entry.steps == 8000


def test_apply_upsert_updates_existing():
    db = _make_db()
    user = _new_user(db)
    existing = models.DailyHealth(user_id=user.id, date="2026-05-02", steps=5000)
    db.add(existing)
    db.commit()
    db.refresh(existing)

    _apply_upsert(db, existing, models.DailyHealth, {"steps": 9000, "calories_out": 600})
    db.commit()
    assert existing.steps == 9000


# ---------------------------------------------------------------------------
# _last_synced_date
# ---------------------------------------------------------------------------

def test_last_synced_date_none_when_empty():
    db = _make_db()
    user = _new_user(db)
    result = _last_synced_date(db, user.id, models.SleepLog)
    assert result is None


def test_last_synced_date_returns_latest():
    db = _make_db()
    user = _new_user(db)
    for date in ["2026-04-01", "2026-05-15", "2026-03-20"]:
        db.add(models.SleepLog(user_id=user.id, fitbit_log_id=f"log_{date}", date=date))
    db.commit()

    result = _last_synced_date(db, user.id, models.SleepLog)
    assert result == "2026-05-15"


# ---------------------------------------------------------------------------
# _determine_sync_range
# ---------------------------------------------------------------------------

def test_determine_sync_range_first_sync():
    db = _make_db()
    user = _new_user(db)
    from_date, to_date = _determine_sync_range(db, user.id)
    from_dt = datetime.strptime(from_date, "%Y-%m-%d")
    to_dt = datetime.strptime(to_date, "%Y-%m-%d")
    assert (to_dt - from_dt).days >= 364


def test_determine_sync_range_incremental():
    db = _make_db()
    user = _new_user(db)
    db.add(models.SleepLog(user_id=user.id, fitbit_log_id="log1", date="2026-05-10"))
    db.commit()

    from_date, _ = _determine_sync_range(db, user.id)
    # Incremental sync re-fetches a 35-day overlap before the latest known date,
    # so late-arriving Fitbit data corrects previously stored days.
    assert from_date == "2026-04-05"


def test_determine_sync_range_full_override():
    db = _make_db()
    user = _new_user(db)
    db.add(models.SleepLog(user_id=user.id, fitbit_log_id="log1", date="2026-05-10"))
    db.commit()

    # full=True ignores the incremental window and re-fetches the full history.
    from_date, to_date = _determine_sync_range(db, user.id, full=True)
    from_dt = datetime.strptime(from_date, "%Y-%m-%d")
    to_dt = datetime.strptime(to_date, "%Y-%m-%d")
    assert (to_dt - from_dt).days >= 364


# ---------------------------------------------------------------------------
# _upsert_sleep
# ---------------------------------------------------------------------------

def _session(external_id="12345678", **overrides):
    values = dict(
        external_id=external_id,
        date="2026-05-01",
        start_time=datetime(2026, 5, 1, 23, 0),
        end_time=datetime(2026, 5, 2, 7, 0),
        duration_ms=28800000,
        efficiency=92,
        minutes_asleep=450,
        minutes_awake=30,
        minutes_to_fall_asleep=10,
        time_in_bed=480,
        minutes_deep=60,
        minutes_light=200,
        minutes_rem=120,
        minutes_wake=30,
    )
    values.update(overrides)
    return SleepSession(**values)


def test_upsert_sleep_creates_record():
    db = _make_db()
    user = _new_user(db)
    assert _upsert_sleep(db, user.id, _session(), "google") is True
    db.commit()

    log = db.query(models.SleepLog).filter(models.SleepLog.external_id == "12345678").first()
    assert log is not None
    assert (log.provider, log.fitbit_log_id) == ("google", "12345678")
    assert log.efficiency == 92
    assert log.minutes_deep == 60
    assert log.minutes_rem == 120


def test_upsert_sleep_skips_missing_external_id():
    db = _make_db()
    user = _new_user(db)
    assert _upsert_sleep(db, user.id, _session(external_id=""), "google") is False


def test_upsert_sleep_updates_existing():
    db = _make_db()
    user = _new_user(db)
    existing = models.SleepLog(
        user_id=user.id, fitbit_log_id="99999", external_id="99999",
        provider="fitbit_legacy", date="2026-04-01", efficiency=80,
    )
    db.add(existing)
    db.commit()

    _upsert_sleep(db, user.id, _session("99999", date="2026-04-01", efficiency=90, start_time=None, end_time=None), "fitbit_legacy")
    db.commit()
    db.expire_all()
    assert db.query(models.SleepLog).count() == 1
    assert db.query(models.SleepLog).one().efficiency == 90


def test_upsert_sleep_merges_overlapping_night_from_another_provider():
    """A legacy row and a Google row of the same night collapse into one (ids differ)."""
    db = _make_db()
    user = _new_user(db)
    legacy = models.SleepLog(
        user_id=user.id, fitbit_log_id="L1", external_id="L1", provider="fitbit_legacy",
        date="2026-05-01", start_time=datetime(2026, 5, 1, 23, 5), end_time=datetime(2026, 5, 2, 6, 55),
    )
    db.add(legacy)
    db.commit()

    _upsert_sleep(db, user.id, _session("G1"), "google")
    db.commit()

    rows = db.query(models.SleepLog).all()
    assert len(rows) == 1
    assert (rows[0].provider, rows[0].external_id) == ("google", "G1")


# ---------------------------------------------------------------------------
# Route endpoint tests
# ---------------------------------------------------------------------------

@pytest.mark.anyio
async def test_fitbit_sync_no_tokens_returns_zero(client, auth_headers):
    resp = await client.post("/fitbit/sync", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["sleep_synced"] == 0
    assert data["days_synced"] == 0
    assert "error" in data


@pytest.mark.anyio
async def test_fitbit_sync_status(client, auth_headers):
    resp = await client.get("/fitbit/sync-status", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "last_sleep_date" in data
    assert "has_data" in data
    assert data["has_data"] is False


@pytest.mark.anyio
async def test_fitbit_sleep_empty(client, auth_headers):
    resp = await client.get("/fitbit/sleep", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.anyio
async def test_fitbit_daily_empty(client, auth_headers):
    resp = await client.get("/fitbit/daily", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == []


# ---------------------------------------------------------------------------
# _upsert_sleep — invalid datetime branch (lines 93-94)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _sync_sleep_range — via mocked fitbit_utils.get_sleep_list (lines 133-145)
# ---------------------------------------------------------------------------


def test_sync_sleep_range_saves_entries():
    db = _make_db()
    user = _new_user(db)
    tokens = models.UserTokens(
        user_id=user.id,
        fitbit_access_token="fake",
        fitbit_refresh_token="fake-r",
    )
    db.add(tokens)
    db.commit()

    from app.routers.fitbit_health import _sync_sleep_range

    mock_entries = [
        {
            "logId": 100001,
            "dateOfSleep": "2026-06-10",
            "efficiency": 88,
            "levels": {"summary": {"deep": {"minutes": 60}}},
        },
        {
            "logId": 100002,
            "dateOfSleep": "2026-06-09",
            "efficiency": 82,
            "levels": {"summary": {}},
        },
    ]

    with patch("app.health.legacy_fitbit.fitbit_utils.get_sleep_list", return_value=mock_entries):
        saved = _sync_sleep_range(db, LegacyFitbitProvider(db, tokens), user.id, "2026-06-01", "2026-06-15")

    assert saved == 2
    db.commit()
    assert db.query(models.SleepLog).filter(models.SleepLog.user_id == user.id).count() == 2


def test_sync_sleep_range_stops_outside_window():
    db = _make_db()
    user = _new_user(db)
    tokens = models.UserTokens(
        user_id=user.id, fitbit_access_token="fake", fitbit_refresh_token="fake-r"
    )
    db.add(tokens)
    db.commit()

    from app.routers.fitbit_health import _sync_sleep_range

    mock_entries = [
        {"logId": 200001, "dateOfSleep": "2026-06-15", "efficiency": 90, "levels": {"summary": {}}},
        {"logId": 200002, "dateOfSleep": "2026-05-01", "efficiency": 80, "levels": {"summary": {}}},
    ]

    with patch("app.health.legacy_fitbit.fitbit_utils.get_sleep_list", return_value=mock_entries):
        saved = _sync_sleep_range(db, LegacyFitbitProvider(db, tokens), user.id, "2026-06-10", "2026-06-16")

    assert saved == 1  # second entry is before from_date → loop breaks


# ---------------------------------------------------------------------------
# _sync_daily_range — via mocked time series (lines 157-194)
# ---------------------------------------------------------------------------


def test_sync_daily_range_saves_days():
    db = _make_db()
    user = _new_user(db)
    tokens = models.UserTokens(
        user_id=user.id, fitbit_access_token="fake", fitbit_refresh_token="fake-r"
    )
    db.add(tokens)
    db.commit()

    from app.routers.fitbit_health import _sync_daily_range

    ts_rows = [
        {"dateTime": "2026-06-10", "value": "8000"},
        {"dateTime": "2026-06-11", "value": "10000"},
    ]

    with (
        patch("app.health.legacy_fitbit.fitbit_utils.get_activity_time_series", return_value=ts_rows),
        patch("app.health.legacy_fitbit.fitbit_utils.get_resting_hr_time_series", return_value={}),
    ):
        days = _sync_daily_range(db, LegacyFitbitProvider(db, tokens), user.id, "2026-06-10", "2026-06-11")

    assert days == 2


def test_sync_daily_range_with_resting_hr():
    db = _make_db()
    user = _new_user(db)
    tokens = models.UserTokens(
        user_id=user.id, fitbit_access_token="fake", fitbit_refresh_token="fake-r"
    )
    db.add(tokens)
    db.commit()

    from app.routers.fitbit_health import _sync_daily_range

    with (
        patch(
            "app.health.legacy_fitbit.fitbit_utils.get_activity_time_series",
            return_value=[{"dateTime": "2026-06-12", "value": "7500"}],
        ),
        patch(
            "app.health.legacy_fitbit.fitbit_utils.get_resting_hr_time_series",
            return_value={"2026-06-12": 58},
        ),
    ):
        days = _sync_daily_range(db, LegacyFitbitProvider(db, tokens), user.id, "2026-06-12", "2026-06-12")

    assert days == 1
    db.commit()
    entry = (
        db.query(models.DailyHealth)
        .filter(models.DailyHealth.user_id == user.id, models.DailyHealth.date == "2026-06-12")
        .first()
    )
    assert entry is not None
    assert entry.resting_heart_rate == 58


# ---------------------------------------------------------------------------
# sync_health_data route — with Fitbit tokens (lines 215-237)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_fitbit_sync_with_tokens(client, auth_headers, db):
    user = db.query(models.User).filter(models.User.email == "user@test.com").first()
    tokens = models.UserTokens(
        user_id=user.id,
        fitbit_access_token="fake-fitbit",
        fitbit_refresh_token="fake-refresh",
    )
    db.add(tokens)
    db.commit()

    with (
        patch("app.routers.fitbit_health._sync_sleep_range", return_value=5),
        patch("app.routers.fitbit_health._sync_daily_range", return_value=30),
    ):
        resp = await client.post("/fitbit/sync", headers=auth_headers)

    assert resp.status_code == 200
    data = resp.json()
    assert data["sleep_synced"] == 5
    assert data["days_synced"] == 30
    assert "from_date" in data
    assert "to_date" in data
