"""Sync routers running on the Google Health provider, plus the neutral route aliases."""
from datetime import datetime, timedelta

import pytest
from test_google_health_provider import FakeHttp, FakeResponse, fixture

from app import models


@pytest.fixture(autouse=True)
def _google_env(monkeypatch):
    monkeypatch.setenv("HEALTH_PROVIDER", "google")


@pytest.fixture
def http(monkeypatch):
    fake = FakeHttp()
    monkeypatch.setattr("app.health.google_http.requests.request", fake)
    return fake


def _user(db):
    return db.query(models.User).filter(models.User.email == "user@test.com").first()


def _connect_google(db):
    user = _user(db)
    db.add(
        models.UserTokens(
            user_id=user.id,
            health_user_id="H1",
            health_access_token="acc",
            health_refresh_token="ref",
            health_token_expires_at=datetime.utcnow() + timedelta(hours=1),
        )
    )
    db.commit()
    return user


def _recent_activity(start: datetime, external_id="555", name="RUNNING"):
    return {
        "name": f"users/1/dataTypes/exercise/dataPoints/{external_id}",
        "exercise": {
            "interval": {
                "startTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "startUtcOffset": "0s",
                "endTime": (start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "endUtcOffset": "0s",
            },
            "exerciseType": name,
            "activeDuration": "3600s",
            "metricsSummary": {"caloriesKcal": 400, "distanceMillimeters": 8000000},
        },
    }


TCX = (
    '<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">'
    "<Activities><Activity><Lap><Track><Trackpoint><Position>"
    "<LatitudeDegrees>40.0</LatitudeDegrees><LongitudeDegrees>-3.0</LongitudeDegrees>"
    "</Position></Trackpoint></Track></Lap></Activity></Activities></TrainingCenterDatabase>"
)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "method,old,new",
    [
        ("get", "/workouts/fitbit-pending", "/workouts/health-pending"),
        ("get", "/fitbit/sync-status", "/health/sync-status"),
        ("get", "/fitbit/sleep", "/health/sleep"),
        ("get", "/fitbit/daily", "/health/daily"),
        ("post", "/fitbit/sync", "/health/sync"),
        ("post", "/workouts/sync-fitbit-bulk", "/workouts/sync-health-bulk"),
        ("post", "/workouts/sync-fitbit-create-missing", "/workouts/sync-health-create-missing"),
    ],
)
async def test_old_and_new_routes_answer_the_same(client, auth_headers, method, old, new):
    first = await getattr(client, method)(old, headers=auth_headers)
    second = await getattr(client, method)(new, headers=auth_headers)
    assert first.status_code == second.status_code == 200
    first_json, second_json = first.json(), second.json()
    for volatile in ("correlation_id", "from_date", "to_date"):
        first_json.pop(volatile, None) if isinstance(first_json, dict) else None
        second_json.pop(volatile, None) if isinstance(second_json, dict) else None
    assert first_json == second_json


@pytest.mark.anyio
async def test_sync_workout_alias_routes_exist(client, auth_headers):
    for path in ("/workouts/nope/sync-health", "/workouts/nope/sync-fitbit"):
        resp = await client.post(path, headers=auth_headers)
        assert resp.status_code in (400, 404)


@pytest.mark.anyio
async def test_legacy_only_user_is_not_connected_on_google(client, db, auth_headers):
    user = _user(db)
    db.add(models.UserTokens(user_id=user.id, fitbit_access_token="old", fitbit_refresh_token="old"))
    db.commit()
    resp = await client.post("/workouts/sync-health-bulk", headers=auth_headers)
    assert resp.json()["outcome"] == "skipped"


@pytest.mark.anyio
async def test_create_missing_imports_google_activities(client, db, auth_headers, http):
    _connect_google(db)
    start = datetime.utcnow().replace(microsecond=0) - timedelta(days=2)
    http.on(
        "GET",
        "dataTypes/exercise/dataPoints",
        FakeResponse(200, {"dataPoints": [_recent_activity(start)]}),
    )
    http.on("GET", "dataTypes/exercise/dataPoints/555:exportExerciseTcx", FakeResponse(200, text=TCX))

    resp = await client.post("/workouts/sync-health-create-missing", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["created"] == 1
    data = db.query(models.FitbitData).one()
    assert (data.provider, data.external_id, data.fitbit_log_id) == ("google", "555", "555")
    assert data.calories == 400 and data.distance_km == 8.0
    assert data.has_gps is True
    assert db.query(models.Workout).one().title == "Run"


@pytest.mark.anyio
async def test_create_missing_is_idempotent(client, db, auth_headers, http):
    _connect_google(db)
    start = datetime.utcnow().replace(microsecond=0) - timedelta(days=2)
    http.on("GET", "dataTypes/exercise/dataPoints", FakeResponse(200, {"dataPoints": [_recent_activity(start)]}))
    http.on("GET", "dataTypes/exercise/dataPoints/555:exportExerciseTcx", FakeResponse(200, text=TCX))
    await client.post("/workouts/sync-health-create-missing", headers=auth_headers)
    again = await client.post("/workouts/sync-health-create-missing", headers=auth_headers)
    assert again.json()["created"] == 0
    assert db.query(models.Workout).count() == 1


@pytest.mark.anyio
async def test_health_pending_lists_activities_with_gps_probe(client, db, auth_headers, http):
    _connect_google(db)
    start = datetime.utcnow().replace(microsecond=0) - timedelta(days=2)
    http.on("GET", "dataTypes/exercise/dataPoints", FakeResponse(200, {"dataPoints": [_recent_activity(start)]}))
    http.on("GET", "dataTypes/exercise/dataPoints/555:exportExerciseTcx", FakeResponse(200, text=TCX))
    pending = (await client.get("/workouts/health-pending", headers=auth_headers)).json()
    assert [p["log_id"] for p in pending] == ["555"]
    assert pending[0]["has_gps"] is True and pending[0]["distance_km"] == 8.0


@pytest.mark.anyio
async def test_rate_limit_surfaces_the_google_code(client, db, auth_headers, http):
    _connect_google(db)
    http.on("GET", "dataTypes/exercise/dataPoints", FakeResponse(429, {}, headers={"Retry-After": "60"}))
    resp = await client.post("/workouts/sync-health-create-missing", headers=auth_headers)
    assert resp.status_code == 429 or resp.status_code in (424, 502, 503)
    assert resp.json()["detail"]["code"] == "GOOGLE_HEALTH_RATE_LIMITED"


@pytest.mark.anyio
async def test_bulk_sync_matches_workout_to_google_activity(client, db, auth_headers, http):
    user = _connect_google(db)
    start = datetime.utcnow().replace(microsecond=0) - timedelta(hours=5)
    workout = models.Workout(user_id=user.id, start_time=start, end_time=start + timedelta(hours=1), title="Run")
    db.add(workout)
    db.commit()
    http.on(
        "GET",
        "dataTypes/exercise/dataPoints",
        FakeResponse(200, {"dataPoints": [_recent_activity(start + timedelta(minutes=2), "777")]}),
    )
    http.on("GET", "dataTypes/exercise/dataPoints/777:exportExerciseTcx", FakeResponse(200, text=TCX))

    resp = await client.post("/workouts/sync-health-bulk", headers=auth_headers)

    assert resp.status_code == 200 and resp.json()["synced"] == 1
    data = db.query(models.FitbitData).one()
    assert (data.provider, data.external_id, data.workout_id) == ("google", "777", workout.id)
    assert data.has_gps is True


@pytest.mark.anyio
async def test_health_sync_stores_google_sleep_and_daily(client, db, auth_headers, http):
    _connect_google(db)
    http.on(
        "GET",
        "dataTypes/sleep/dataPoints",
        FakeResponse(200, {"dataPoints": fixture("11_sleep_list_page1")["body"]["dataPoints"]}),
    )
    http.on("POST", "steps/dataPoints:dailyRollUp", FakeResponse(200, fixture("13_rollup_steps")["body"]))
    for name in ("distance", "total-calories", "floors", "active-minutes"):
        http.on("POST", f"{name}/dataPoints:dailyRollUp", FakeResponse(200, {}))
    http.on("GET", "daily-resting-heart-rate/dataPoints", FakeResponse(200, {}))

    resp = await client.post("/health/sync?full=true", headers=auth_headers)

    assert resp.status_code == 200
    assert resp.json()["sleep_synced"] > 0 and resp.json()["days_synced"] > 0
    assert {s.provider for s in db.query(models.SleepLog)} == {"google"}
    assert {d.provider for d in db.query(models.DailyHealth)} == {"google"}
