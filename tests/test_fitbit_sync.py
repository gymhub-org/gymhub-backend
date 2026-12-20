"""Tests for fitbit_sync.py — route handlers and _activity_matches_any_workout branches."""
import uuid
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from app import models
from app.fitbit_utils import FitbitSyncFailure
from app.routers.fitbit_sync import _activity_matches_any_workout, _fitbit_sync_cutoff
from app.health.legacy_fitbit import _to_activity

def _act(raw: dict):
    """Build the neutral DTO from a Fitbit-shaped dict (startTime defaults to a fixed instant)."""
    return _to_activity({"startTime": "2026-01-01T00:00:00Z", **raw})



@pytest.fixture(autouse=True)
def fitbit_catalog():
    with patch(
        "app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range",
        return_value=[],
    ) as catalog:
        yield catalog


def _get_user(db):
    return db.query(models.User).filter(models.User.email == "user@test.com").first()


def _fitbit_tokens(db, user_id):
    tokens = models.UserTokens(
        user_id=user_id,
        fitbit_access_token="fitbit-tok",
        fitbit_refresh_token="fitbit-ref",
    )
    db.add(tokens)
    db.commit()
    return tokens


def _make_workout(db, user_id, *, title="Test", start=None, end=None, fitbit_log_id=None):
    start = start or datetime.utcnow() - timedelta(hours=2)
    end = end or start + timedelta(hours=1)
    w = models.Workout(user_id=user_id, title=title, start_time=start, end_time=end)
    db.add(w)
    db.flush()
    if fitbit_log_id is not None:
        fd = models.FitbitData(
            workout_id=w.id, fitbit_log_id=fitbit_log_id, activity_name="Run"
        )
        db.add(fd)
    db.commit()
    db.refresh(w)
    return w


# ---------------------------------------------------------------------------
# _activity_matches_any_workout — missing branches
# ---------------------------------------------------------------------------


def test_activity_matches_gym_midpoint_branch():
    """Gym activity whose start is >3 h away but workout midpoint falls inside the activity."""
    w = MagicMock()
    w.start_time = datetime(2026, 6, 1, 10, 0)
    w.end_time = datetime(2026, 6, 1, 11, 0)
    # Midpoint = 10:30. Activity window 09:00–11:30 covers the midpoint.
    activity = {
        "activityName": "Weights",
        "startTime": "2026-06-01T09:00:00Z",
        "duration": 9000000,  # 2.5 h → ends 11:30
    }
    assert _activity_matches_any_workout(_act(activity), [w]) is True


def test_activity_matches_cardio_by_fd_activity_name():
    """Cardio branch: workout has fitbit_data whose activity_name matches."""
    w = MagicMock()
    w.start_time = datetime(2026, 6, 2, 10, 0)
    w.end_time = datetime(2026, 6, 2, 11, 0)
    w.title = "Other"
    fd = MagicMock()
    fd.activity_name = "Run"
    w.fitbit_data = fd
    activity = {
        "activityName": "Run",
        "startTime": "2026-06-02T10:05:00Z",
        "duration": 3600000,
    }
    assert _activity_matches_any_workout(_act(activity), [w]) is True


def test_activity_matches_cardio_by_title():
    """Cardio branch: no fitbit_data, workout title matches activity name."""
    w = MagicMock()
    w.start_time = datetime(2026, 6, 2, 10, 0)
    w.end_time = datetime(2026, 6, 2, 11, 0)
    w.title = "run"
    w.fitbit_data = None
    activity = {
        "activityName": "Run",
        "startTime": "2026-06-02T10:05:00Z",
        "duration": 3600000,
    }
    assert _activity_matches_any_workout(_act(activity), [w]) is True


def test_activity_matches_cardio_no_match():
    """Cardio branch: different activity name → no match."""
    w = MagicMock()
    w.start_time = datetime(2026, 6, 2, 10, 0)
    w.end_time = datetime(2026, 6, 2, 11, 0)
    w.title = "Pecho"
    w.fitbit_data = None
    activity = {
        "activityName": "Run",
        "startTime": "2026-06-02T10:05:00Z",
        "duration": 3600000,
    }
    assert _activity_matches_any_workout(_act(activity), [w]) is False


def test_activity_matches_cardio_fd_name_mismatch():
    """Cardio branch: workout has fitbit_data but activity_name doesn't match."""
    w = MagicMock()
    w.start_time = datetime(2026, 6, 2, 10, 0)
    w.end_time = datetime(2026, 6, 2, 11, 0)
    w.title = "Pecho"
    fd = MagicMock()
    fd.activity_name = "Swim"
    w.fitbit_data = fd
    activity = {
        "activityName": "Run",
        "startTime": "2026-06-02T10:05:00Z",
        "duration": 3600000,
    }
    assert _activity_matches_any_workout(_act(activity), [w]) is False


# ---------------------------------------------------------------------------
# sync_fitbit_bulk — POST /workouts/sync-fitbit-bulk
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_sync_fitbit_bulk_no_tokens(client, auth_headers):
    # Fitbit is an optional, best-effort step in the calendar sync flow, so a
    # missing connection returns gracefully (200) rather than raising 400.
    resp = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["synced"] == 0
    assert data["skipped"] == "fitbit_not_connected"


@pytest.mark.anyio
async def test_sync_fitbit_bulk_no_workouts(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    resp = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["synced"] == 0
    assert data["total"] == 0


@pytest.mark.anyio
async def test_sync_fitbit_bulk_no_matching_activity(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    _make_workout(db, user.id)
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=None):
        resp = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["not_found"] == 1


@pytest.mark.anyio
async def test_sync_fitbit_bulk_creates_fitbit_data(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    workout = _make_workout(db, user.id)
    mock_activity = {
        "logId": 111222,
        "startTime": "2026-01-01T10:00:00.000Z",
        "calories": 350,
        "averageHeartRate": 130,
        "duration": 3600000,
        "distance": 0.0,
        "elevationGain": 0.0,
        "activityName": "Weights",
    }
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=mock_activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps") as probe,
    ):
        resp = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)
    probe.assert_not_called()
    assert resp.status_code == 200
    assert resp.json()["synced"] == 1
    db.expire_all()
    stored = (
        db.query(models.FitbitData)
        .filter(models.FitbitData.workout_id == workout.id)
        .one()
    )
    assert stored.fitbit_log_id == "111222"
    assert stored.activity_name == "Weights"


@pytest.mark.anyio
async def test_sync_fitbit_bulk_updates_existing_fitbit_data(client, auth_headers, db):
    """Workout already has FitbitData without log_id → it gets updated."""
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id)
    # Add FitbitData without log_id
    fd = models.FitbitData(workout_id=w.id, calories=200, activity_name="Weights")
    db.add(fd)
    db.commit()

    mock_activity = {
        "logId": 333444,
        "startTime": "2026-01-01T10:00:00.000Z",
        "calories": 450,
        "averageHeartRate": 135,
        "duration": 3600000,
        "distance": 0.0,
        "elevationGain": 0.0,
        "activityName": "Weights",
    }
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=mock_activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
    ):
        resp = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["synced"] == 1


@pytest.mark.anyio
async def test_sync_fitbit_bulk_round_trips_correlation_and_logs(
    client, auth_headers, db, caplog
):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    correlation_id = str(uuid.uuid4())
    with caplog.at_level("INFO", logger="app.routers.fitbit_sync"):
        resp = await client.post(
            "/workouts/sync-fitbit-bulk",
            headers={**auth_headers, "X-Correlation-ID": correlation_id},
        )

    assert resp.status_code == 200
    assert resp.json()["correlation_id"] == correlation_id
    assert resp.json()["outcome"] == "no_data"
    records = [record for record in caplog.records if hasattr(record, "correlation_id")]
    assert [record.event for record in records] == [
        "fitbit_sync.started",
        "fitbit_sync.completed",
    ]
    assert all(record.correlation_id == correlation_id for record in records)


@pytest.mark.anyio
async def test_sync_fitbit_bulk_replaces_invalid_correlation(client, auth_headers):
    resp = await client.post(
        "/workouts/sync-fitbit-bulk",
        headers={**auth_headers, "X-Correlation-ID": "not-safe arbitrary log text"},
    )

    assert resp.status_code == 200
    assert str(uuid.UUID(resp.json()["correlation_id"])) == resp.json()["correlation_id"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("failure",),
    [
        (FitbitSyncFailure("fitbit_auth", "FITBIT_REAUTH_REQUIRED", 424, False),),
        (FitbitSyncFailure("fitbit_api", "FITBIT_API_RATE_LIMITED", 503, True, 429),),
        (FitbitSyncFailure("processing", "FITBIT_RESPONSE_INVALID", 502, False),),
    ],
)
async def test_sync_fitbit_bulk_maps_safe_typed_failures(
    client, auth_headers, db, failure
):
    """Provider failures interrupt the bulk sync; the endpoint returns PARTIAL
    with a 200 status so the frontend can surface the issue via the response
    body rather than an HTTP-level error."""
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    _make_workout(db, user.id)
    correlation_id = str(uuid.uuid4())
    with patch(
        "app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity",
        side_effect=failure,
    ):
        resp = await client.post(
            "/workouts/sync-fitbit-bulk",
            headers={**auth_headers, "X-Correlation-ID": correlation_id},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["outcome"] == "partial"
    assert len(body["issues"]) >= 1
    issue = body["issues"][0]
    assert issue["code"] == failure.code
    assert issue["retryable"] is failure.retryable


@pytest.mark.anyio
async def test_sync_fitbit_bulk_partial_processing_persists_valid_data(
    client, auth_headers, db
):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    valid_workout = _make_workout(
        db, user.id, start=datetime(2026, 6, 11, 10), end=datetime(2026, 6, 11, 11)
    )
    _make_workout(db, user.id)
    valid = {
        "logId": 123,
        "startTime": "2026-01-01T10:00:00.000Z",
        "duration": 1000,
        "activityName": "Weights",
    }
    processing_failure = FitbitSyncFailure(
        "processing", "FITBIT_ACTIVITY_PROCESSING_FAILED", 500, False
    )
    with (
        patch(
            "app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity",
            side_effect=[processing_failure, valid],
        ),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
    ):
        resp = await client.post("/workouts/sync-fitbit-bulk?days=365", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["outcome"] == "partial"
    assert resp.json()["failed"] == 1
    assert resp.json()["synced"] == 1
    assert resp.json()["issues"][0]["count"] == 1
    db.expire_all()
    assert (
        db.query(models.FitbitData)
        .filter(models.FitbitData.workout_id == valid_workout.id)
        .one()
        .fitbit_log_id
        == "123"
    )


@pytest.mark.anyio
async def test_sync_fitbit_bulk_aborts_after_provider_failure(client, auth_headers, db):
    """Provider failures abort the main loop immediately (only calls
    get_fitbit_activity once) and return PARTIAL with 200."""
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    _make_workout(db, user.id)
    _make_workout(db, user.id, start=datetime(2026, 6, 11, 10), end=datetime(2026, 6, 11, 11))
    failure = FitbitSyncFailure("fitbit_api", "FITBIT_API_UNAVAILABLE", 503, True)
    with patch(
        "app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", side_effect=failure
    ) as get_activity:
        resp = await client.post("/workouts/sync-fitbit-bulk?days=365", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["outcome"] == "partial"
    assert get_activity.call_count == 1


@pytest.mark.anyio
async def test_sync_fitbit_bulk_rolls_back_persistence_failure(
    client, auth_headers, db, caplog
):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    workout = _make_workout(db, user.id)
    activity = {"startTime": "2026-01-01T10:00:00.000Z", "logId": 456, "duration": 1000, "activityName": "Weights"}
    original_flush = db.flush
    flush_calls = 0

    def fail_final_flush(*args, **kwargs):
        nonlocal flush_calls
        flush_calls += 1
        if flush_calls == 1:
            raise RuntimeError("SQL with private provider body")
        return original_flush(*args, **kwargs)

    caplog.set_level("INFO", logger="app.routers.fitbit_sync")
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
        patch.object(db, "flush", side_effect=fail_final_flush),
        patch.object(db, "rollback", wraps=db.rollback) as rollback,
    ):
        resp = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)

    assert resp.status_code == 500
    assert resp.json()["detail"]["stage"] == "database_persistence"
    assert "SQL" not in resp.text
    rollback.assert_called()
    failed_record = next(
        record for record in caplog.records if getattr(record, "event", None) == "fitbit_sync.failed"
    )
    assert failed_record.exception_type == "RuntimeError"
    assert "private provider body" not in caplog.text
    db.expire_all()
    assert (
        db.query(models.FitbitData)
        .filter(models.FitbitData.workout_id == workout.id)
        .count()
        == 0
    )


@pytest.mark.anyio
async def test_sync_fitbit_bulk_completes_provider_work_before_staging(
    client, auth_headers, db
):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    _make_workout(db, user.id)
    activity = {"startTime": "2026-01-01T10:00:00.000Z", "logId": 789, "duration": 1000, "activityName": "Weights"}

    def assert_no_staged_fitbit_data(*args, **kwargs):
        assert db.query(models.FitbitData).count() == 0
        return False

    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=activity),
        patch(
            "app.routers.fitbit_sync.fitbit_utils.probe_has_gps",
            side_effect=assert_no_staged_fitbit_data,
        ),
    ):
        resp = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)

    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# sync_fitbit_create_missing — POST /workouts/sync-fitbit-create-missing
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_no_tokens(client, auth_headers):
    resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["created"] == 0


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_no_activities(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range", return_value=[]):
        resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["created"] == 0


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_skips_walk(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    activities = [{"activityName": "Walk", "startTime": "2026-06-10T10:00:00Z", "duration": 1800000}]
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range", return_value=activities):
        resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["created"] == 0


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_creates_run(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    # Pre-create cardio exercise so it gets attached
    muscle = models.Muscle(name="abdomen_csm")
    db.add(muscle)
    db.flush()
    cardio_ex = models.Exercise(name="cardio", muscle_id=muscle.id)
    db.add(cardio_ex)
    db.commit()

    activities = [
        {
            "logId": 999888,
            "activityName": "Run",
            "activityTypeId": 90009,
            "startTime": "2026-06-10T07:00:00Z",
            "duration": 3600000,
            "calories": 400,
            "averageHeartRate": 155,
            "distance": 8.0,
            "elevationGain": 50.0,
        }
    ]
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range", return_value=activities),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps") as probe,
    ):
        resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)
    probe.assert_not_called()
    assert resp.status_code == 200
    assert resp.json()["created"] == 1


@pytest.mark.anyio
async def test_fitbit_sync_cutoff_uses_latest_linked_timestamp_not_log_id(auth_headers, db):
    user = _get_user(db)
    older = _make_workout(db, user.id, start=datetime(2026, 7, 1), fitbit_log_id="999")
    latest = _make_workout(db, user.id, start=datetime(2026, 7, 8), fitbit_log_id="100")
    assert older.start_time < latest.start_time
    assert _fitbit_sync_cutoff(db, user.id, None) == latest.start_time - timedelta(days=2)


@pytest.mark.anyio
async def test_bulk_reuses_catalog_and_never_probes_tcx(client, auth_headers, db, fitbit_catalog):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    _make_workout(db, user.id)
    _make_workout(db, user.id, start=datetime.utcnow() - timedelta(hours=4))
    activities = [
        {"startTime": "2026-01-01T10:00:00.000Z", "logId": 1, "duration": 1000, "activityName": "Weights"},
        {"startTime": "2026-01-01T10:00:00.000Z", "logId": 2, "duration": 1000, "activityName": "Weights"},
    ]
    fitbit_catalog.return_value = activities
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", side_effect=activities),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps") as probe,
    ):
        response = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)
    assert response.json()["synced"] == 2
    assert fitbit_catalog.call_count == 1
    probe.assert_not_called()


@pytest.mark.anyio
async def test_bulk_stops_all_provider_work_after_rate_limit(client, auth_headers, db, fitbit_catalog):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    _make_workout(db, user.id)
    fitbit_catalog.side_effect = FitbitSyncFailure(
        "fitbit_api", "FITBIT_API_RATE_LIMITED", 503, True, 429, 0, 120
    )
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity") as match:
        response = await client.post("/workouts/sync-fitbit-bulk", headers=auth_headers)
    assert response.json()["issues"][0]["code"] == "FITBIT_API_RATE_LIMITED"
    assert fitbit_catalog.call_count == 1
    match.assert_not_called()


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_skips_existing_log_id(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    _make_workout(db, user.id, fitbit_log_id="555666")

    activities = [
        {
            "logId": 555666,
            "activityName": "Run",
            "startTime": "2026-06-10T07:00:00Z",
            "duration": 3600000,
            "calories": 400,
        }
    ]
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range", return_value=activities):
        resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["created"] == 0


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_invalid_start_time(client, auth_headers, db):
    """Activity with invalid startTime is skipped via except."""
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    activities = [
        {
            "logId": 777888,
            "activityName": "Run",
            "startTime": "bad-time",
            "duration": 3600000,
        }
    ]
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range", return_value=activities):
        resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["created"] == 0
    assert resp.json()["failed"] == 1
    assert resp.json()["outcome"] == "partial"


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_partial_persists_valid_activity(
    client, auth_headers, db
):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    activities = [
        {"logId": 1, "activityName": "Run", "startTime": "invalid", "duration": 1000},
        {
            "logId": 2,
            "activityName": "Run",
            "startTime": "2026-06-10T07:00:00Z",
            "duration": 1000,
        },
    ]
    with (
        patch(
            "app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range",
            return_value=activities,
        ),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
    ):
        resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["created"] == 1
    assert resp.json()["failed"] == 1
    assert resp.json()["outcome"] == "partial"
    db.expire_all()
    assert db.query(models.FitbitData).filter(models.FitbitData.fitbit_log_id == "2").count() == 1


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_maps_provider_failure(
    client, auth_headers, db
):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    failure = FitbitSyncFailure("fitbit_api", "FITBIT_API_TIMEOUT", 504, True)
    with patch(
        "app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range",
        side_effect=failure,
    ):
        resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)

    assert resp.status_code == 504
    assert resp.json()["detail"]["code"] == "FITBIT_API_TIMEOUT"
    assert resp.status_code != 401


@pytest.mark.anyio
async def test_sync_fitbit_create_missing_rolls_back_all_rows(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    activity = {
        "logId": 3,
        "activityName": "Run",
        "startTime": "2026-06-10T07:00:00Z",
        "duration": 1000,
    }
    original_flush = db.flush
    flush_calls = 0

    def fail_second_flush(*args, **kwargs):
        nonlocal flush_calls
        flush_calls += 1
        if flush_calls == 2:
            raise RuntimeError("private SQL text")
        return original_flush(*args, **kwargs)

    with (
        patch(
            "app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range",
            return_value=[activity],
        ),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
        patch.object(db, "flush", side_effect=fail_second_flush),
    ):
        resp = await client.post("/workouts/sync-fitbit-create-missing", headers=auth_headers)

    assert resp.status_code == 500
    assert resp.json()["detail"]["code"] == "FITBIT_PERSISTENCE_FAILED"
    assert "private SQL" not in resp.text
    db.expire_all()
    assert db.query(models.FitbitData).filter(models.FitbitData.fitbit_log_id == "3").count() == 0


# ---------------------------------------------------------------------------
# list_fitbit_pending — GET /workouts/fitbit-pending
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_fitbit_pending_no_tokens(client, auth_headers):
    resp = await client.get("/workouts/fitbit-pending", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.anyio
async def test_fitbit_pending_lists_unimported(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    activities = [
        {
            "logId": 5001,
            "activityName": "Run",
            "activityTypeId": 90009,
            "startTime": "2026-06-15T08:00:00Z",
            "duration": 1800000,
            "distance": 5.0,
            "calories": 300,
            "hasGps": False,
        },
        {"activityName": "Walk", "startTime": "2026-06-15T12:00:00Z", "duration": 600000},
    ]
    with patch(
        "app.routers.fitbit_sync.fitbit_utils.get_fitbit_activities_range",
        return_value=activities,
    ):
        resp = await client.get("/workouts/fitbit-pending", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    # Walk is skipped by _should_skip_activity; only the Run is pending.
    assert len(data) == 1
    assert data[0]["activity_name"] == "Run"
    assert data[0]["log_id"] == "5001"


# ---------------------------------------------------------------------------
# sync_fitbit_to_workout — POST /workouts/{workout_id}/sync-fitbit
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_not_found(client, auth_headers):
    resp = await client.post("/workouts/00000000-0000-0000-0000-000000000000/sync-fitbit", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_no_tokens(client, auth_headers, db):
    user = _get_user(db)
    w = _make_workout(db, user.id)
    resp = await client.post(f"/workouts/{w.id}/sync-fitbit", headers=auth_headers)
    assert resp.status_code == 400


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_no_activity(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id)
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=None):
        resp = await client.post(f"/workouts/{w.id}/sync-fitbit", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_success_weights(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id)
    mock_activity = {
        "logId": 12300,
        "startTime": "2026-01-01T10:00:00.000Z",
        "calories": 350,
        "averageHeartRate": 130,
        "duration": 3600000,
        "distance": 0.0,
        "elevationGain": 0.0,
        "activityName": "Weights",
        "hasGps": False,
    }
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=mock_activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
    ):
        resp = await client.post(f"/workouts/{w.id}/sync-fitbit", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["calories"] == 350


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_connected_gps_sets_has_gps(client, auth_headers, db):
    """Connected GPS reports hasGps=False in the list, but the TCX has trackpoints.

    Regression for the GPS map not showing: has_gps must come from the TCX probe,
    not the unreliable activities-list flag.
    """
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id)
    mock_activity = {
        "logId": 67890,
        "startTime": "2026-01-01T10:00:00.000Z",
        "calories": 400,
        "averageHeartRate": 150,
        "duration": 3600000,
        "distance": 8.0,
        "elevationGain": 25.0,
        "activityName": "Run",
        "hasGps": False,  # Connected GPS — list flag lies
    }
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=mock_activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=True),
    ):
        resp = await client.post(f"/workouts/{w.id}/sync-fitbit", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["has_gps"] is True


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_run_creates_cardio_set(client, auth_headers, db):
    """Run activity with existing 'cardio' exercise creates a cardio ExerciseSet."""
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id)
    muscle = models.Muscle(name="abdomen_sfr")
    db.add(muscle)
    db.flush()
    cardio_ex = models.Exercise(name="cardio", muscle_id=muscle.id)
    db.add(cardio_ex)
    db.commit()

    mock_activity = {
        "logId": 45678,
        "startTime": "2026-01-01T10:00:00.000Z",
        "calories": 450,
        "averageHeartRate": 155,
        "duration": 3600000,
        "distance": 8.0,
        "elevationGain": 20.0,
        "activityName": "Run",
        "hasGps": True,
    }
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=mock_activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
    ):
        resp = await client.post(f"/workouts/{w.id}/sync-fitbit", headers=auth_headers)
    assert resp.status_code == 200
    db.expire_all()
    sets = db.query(models.ExerciseSet).filter(models.ExerciseSet.workout_id == w.id).all()
    assert any(s.exercise_id == cardio_ex.id for s in sets)


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_run_no_cardio_exercise(client, auth_headers, db):
    """Run activity with no 'cardio' exercise and non-root user → just saves FitbitData."""
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id)
    mock_activity = {
        "logId": 99100,
        "startTime": "2026-01-01T10:00:00.000Z",
        "calories": 300,
        "averageHeartRate": 145,
        "duration": 2400000,
        "distance": 5.0,
        "elevationGain": 0.0,
        "activityName": "Run",
        "hasGps": False,
    }
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=mock_activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
    ):
        resp = await client.post(f"/workouts/{w.id}/sync-fitbit", headers=auth_headers)
    assert resp.status_code == 200


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_updates_calendar(client, auth_headers, db):
    """When tokens have selected_calendar_id, google calendar is updated."""
    user = _get_user(db)
    tokens = _fitbit_tokens(db, user.id)
    tokens.selected_calendar_id = "cal-abc"
    tokens.google_access_token = "goog-tok"
    db.commit()
    w = _make_workout(db, user.id)
    mock_activity = {
        "logId": 55500,
        "startTime": "2026-01-01T10:00:00.000Z",
        "calories": 300,
        "averageHeartRate": 130,
        "duration": 3600000,
        "distance": 0.0,
        "elevationGain": 0.0,
        "activityName": "Weights",
        "hasGps": False,
    }
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=mock_activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
        patch("app.routers.fitbit_sync.update_google_calendar_event", return_value="ev-123"),
    ):
        resp = await client.post(f"/workouts/{w.id}/sync-fitbit", headers=auth_headers)
    assert resp.status_code == 200


@pytest.mark.anyio
async def test_sync_fitbit_to_workout_root_creates_cardio_exercise(client, root_headers, db):
    """Root user with abdomen muscle and no cardio exercise → creates cardio exercise."""
    user = db.query(models.User).filter(models.User.email == "root@test.com").first()
    tokens = models.UserTokens(
        user_id=user.id,
        fitbit_access_token="root-fitbit",
        fitbit_refresh_token="root-ref",
    )
    db.add(tokens)
    db.flush()
    muscle = models.Muscle(name="abdomen")
    db.add(muscle)
    db.flush()
    w = models.Workout(
        user_id=user.id,
        title="Root Run",
        start_time=datetime(2026, 6, 12, 10, 0),
        end_time=datetime(2026, 6, 12, 11, 0),
    )
    db.add(w)
    db.commit()

    mock_activity = {
        "logId": 77700,
        "startTime": "2026-01-01T10:00:00.000Z",
        "calories": 380,
        "averageHeartRate": 158,
        "duration": 3600000,
        "distance": 9.0,
        "elevationGain": 30.0,
        "activityName": "Run",
        "hasGps": False,
    }
    with (
        patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_activity", return_value=mock_activity),
        patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=False),
    ):
        resp = await client.post(f"/workouts/{w.id}/sync-fitbit", headers=root_headers)
    assert resp.status_code == 200
    db.expire_all()
    cardio_ex = db.query(models.Exercise).filter(models.Exercise.name == "cardio").first()
    assert cardio_ex is not None


# ---------------------------------------------------------------------------
# sync_gps_flags — POST /workouts/sync-gps-flags
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_sync_gps_flags_no_tokens(client, auth_headers):
    resp = await client.post("/workouts/sync-gps-flags", headers=auth_headers)
    assert resp.status_code == 400


@pytest.mark.anyio
async def test_sync_gps_flags_no_candidates(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    resp = await client.post("/workouts/sync-gps-flags", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["checked"] == 0


@pytest.mark.anyio
async def test_sync_gps_flags_updates_record(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id)
    fd = models.FitbitData(
        workout_id=w.id,
        fitbit_log_id="log-gps-1",
        has_gps=False,
        activity_name="Run",
    )
    db.add(fd)
    db.commit()

    with patch("app.routers.fitbit_sync.fitbit_utils.probe_has_gps", return_value=True):
        resp = await client.post("/workouts/sync-gps-flags", headers=auth_headers)

    assert resp.status_code == 200
    data = resp.json()
    assert data["updated"] == 1
    assert data["checked"] == 1


@pytest.mark.anyio
async def test_sync_gps_flags_skips_weights(client, auth_headers, db):
    """FitbitData with activity_name='Weights' is skipped."""
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id)
    fd = models.FitbitData(
        workout_id=w.id,
        fitbit_log_id="log-weights-1",
        has_gps=False,
        activity_name="Weights",
    )
    db.add(fd)
    db.commit()

    resp = await client.post("/workouts/sync-gps-flags", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["checked"] == 0


# ---------------------------------------------------------------------------
# get_workout_route — GET /workouts/{workout_id}/route
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_get_workout_route_not_found(client, auth_headers):
    resp = await client.get("/workouts/00000000-0000-0000-0000-000000000000/route", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_get_workout_route_no_fitbit_data(client, auth_headers, db):
    user = _get_user(db)
    w = _make_workout(db, user.id)
    resp = await client.get(f"/workouts/{w.id}/route", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_get_workout_route_no_tokens(client, auth_headers, db):
    user = _get_user(db)
    w = _make_workout(db, user.id, fitbit_log_id="log-route-1")
    resp = await client.get(f"/workouts/{w.id}/route", headers=auth_headers)
    assert resp.status_code == 400


@pytest.mark.anyio
async def test_get_workout_route_no_points(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id, fitbit_log_id="log-route-2")
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_route", return_value=[]):
        resp = await client.get(f"/workouts/{w.id}/route", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_get_workout_route_success(client, auth_headers, db):
    user = _get_user(db)
    _fitbit_tokens(db, user.id)
    w = _make_workout(db, user.id, fitbit_log_id="log-route-3")
    points = [{"lat": 40.4, "lon": -3.7, "ele": 650.0}]
    with patch("app.routers.fitbit_sync.fitbit_utils.get_fitbit_route", return_value=points):
        resp = await client.get(f"/workouts/{w.id}/route", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["lat"] == 40.4
