"""LegacyFitbitProvider: Fitbit shapes in, neutral DTOs/errors out. HTTP is mocked."""
import uuid
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
import requests
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import fitbit_utils, models
from app.database import Base
from app.health import (
    DailyMetrics,
    HealthActivity,
    HealthRateLimitedError,
    HealthReauthRequiredError,
    HealthRequestRejectedError,
    HealthResponseInvalidError,
    HealthTokens,
    HealthUnavailableError,
    LegacyFitbitProvider,
    RoutePoint,
    SleepSession,
    ZoneMinutes,
)

TCX = """<?xml version="1.0"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
 <Activities><Activity><Lap><Track>
  <Trackpoint><Position><LatitudeDegrees>40.1</LatitudeDegrees>
   <LongitudeDegrees>-3.2</LongitudeDegrees></Position>
   <AltitudeMeters>650.5</AltitudeMeters></Trackpoint>
  <Trackpoint><Position><LatitudeDegrees>40.2</LatitudeDegrees>
   <LongitudeDegrees>-3.3</LongitudeDegrees></Position></Trackpoint>
  <Trackpoint><HeartRateBpm><Value>120</Value></HeartRateBpm></Trackpoint>
 </Track></Lap></Activity></Activities>
</TrainingCenterDatabase>"""


def _make_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


@pytest.fixture()
def db():
    session = _make_db()
    yield session
    session.close()


@pytest.fixture()
def tokens(db):
    user = models.User(id=str(uuid.uuid4()), email=f"u{uuid.uuid4().hex[:6]}@t.com", name="U")
    db.add(user)
    db.flush()
    row = models.UserTokens(
        user_id=user.id, fitbit_access_token="access", fitbit_refresh_token="refresh"
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture()
def provider(db, tokens):
    return LegacyFitbitProvider(db, tokens)


@pytest.fixture(autouse=True)
def fitbit_credentials(monkeypatch):
    monkeypatch.setattr(fitbit_utils, "FITBIT_CLIENT_ID", "cid")
    monkeypatch.setattr(fitbit_utils, "FITBIT_CLIENT_SECRET", "secret")
    monkeypatch.delenv("BACKEND_HOST", raising=False)
    monkeypatch.setenv("BACKEND_URL", "http://api.test")
    monkeypatch.delenv("FITBIT_REDIRECT_URI", raising=False)


def _resp(status=200, payload=None, text="", headers=None):
    response = MagicMock(spec=requests.Response)
    response.status_code = status
    response.headers = headers or {}
    response.text = text
    if payload is None:
        response.json.side_effect = ValueError("no json")
    else:
        response.json.return_value = payload
    return response


def _activity(**overrides):
    base = {
        "logId": 42,
        "activityName": "Run",
        "activityTypeId": 90009,
        "startTime": "2026-03-01T10:00:00.000Z",
        "duration": 1_800_000,
        "calories": 300,
        "averageHeartRate": 150,
        "distance": 5.2,
        "elevationGain": 12.5,
        "hasGps": True,
        "activeZoneMinutes": {
            "minutesInHeartRateZones": [
                {"type": "FAT_BURN", "minutes": 4},
                {"type": "CARDIO", "minutes": 9},
                {"type": "PEAK", "minutes": 2},
            ]
        },
    }
    base.update(overrides)
    return base


# -- activities ---------------------------------------------------------------


def test_list_activities_maps_fitbit_payload_to_neutral_dto(provider):
    payload = {"activities": [_activity()], "pagination": {}}

    with patch.object(fitbit_utils.requests, "get", return_value=_resp(payload=payload)) as get:
        result = provider.list_activities(after=datetime(2026, 1, 1))

    assert get.call_args.args[0].startswith("https://api.fitbit.com/1.1/user/-/activities/list.json")
    assert result == [
        HealthActivity(
            external_id="42",
            name="Run",
            start_time=datetime(2026, 3, 1, 10, 0),
            duration_ms=1_800_000,
            calories=300,
            avg_heart_rate=150,
            distance_km=5.2,
            elevation_gain_m=12.5,
            has_gps=True,
            zone_minutes=ZoneMinutes(fat_burn=4, cardio=9, peak=2),
            activity_type_id=90009,
        )
    ]


def test_list_activities_excludes_plain_walks(provider):
    payload = {"activities": [_activity(activityName="Walk"), _activity(logId=7)]}

    with patch.object(fitbit_utils.requests, "get", return_value=_resp(payload=payload)):
        result = provider.list_activities(after=datetime(2026, 1, 1))

    assert [a.external_id for a in result] == ["7"]


def test_list_activities_degrades_to_empty_on_http_error_when_not_strict(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(status=500)):
        assert provider.list_activities(after=datetime(2026, 1, 1)) == []


def test_list_activities_strict_maps_rate_limit_to_neutral_error(provider):
    limited = _resp(
        status=429,
        headers={"fitbit-rate-limit-remaining": "0", "fitbit-rate-limit-reset": "90"},
    )

    with patch.object(fitbit_utils.requests, "get", return_value=limited):
        with pytest.raises(HealthRateLimitedError) as caught:
            provider.list_activities(after=datetime(2026, 1, 1), strict=True)

    error = caught.value
    assert (error.code, error.status_code, error.retryable) == ("FITBIT_API_RATE_LIMITED", 503, True)
    assert (error.provider_status, error.rate_limit_remaining, error.rate_limit_reset_seconds) == (429, 0, 90)


def test_list_activities_strict_maps_timeout_to_unavailable(provider):
    with patch.object(fitbit_utils.requests, "get", side_effect=requests.Timeout):
        with pytest.raises(HealthUnavailableError) as caught:
            provider.list_activities(after=datetime(2026, 1, 1), strict=True)

    assert caught.value.code == "FITBIT_API_TIMEOUT"
    assert caught.value.retryable is True


def test_list_activities_strict_maps_invalid_payload(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(payload={"nope": 1})):
        with pytest.raises(HealthResponseInvalidError):
            provider.list_activities(after=datetime(2026, 1, 1), strict=True)


def test_list_activities_strict_maps_rejection(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(status=403)):
        with pytest.raises(HealthRequestRejectedError) as caught:
            provider.list_activities(after=datetime(2026, 1, 1), strict=True)

    assert caught.value.provider_status == 403


def test_list_activities_collects_unparseable_records_in_processing_failures(provider):
    payload = {"activities": [{"logId": 1}, _activity(logId=2)]}
    failures: list = []

    with patch.object(fitbit_utils.requests, "get", return_value=_resp(payload=payload)):
        result = provider.list_activities(
            after=datetime(2026, 1, 1), strict=True, processing_failures=failures
        )

    assert [a.external_id for a in result] == ["2"]
    assert failures == ["FITBIT_ACTIVITY_PROCESSING_FAILED"]


def test_list_activities_missing_token_raises_reauth_in_strict_mode(db, tokens):
    tokens.fitbit_access_token = None
    db.commit()

    with pytest.raises(HealthReauthRequiredError):
        LegacyFitbitProvider(db, tokens).list_activities(after=datetime(2026, 1, 1), strict=True)


def test_find_activity_returns_closest_match_as_dto(provider):
    payload = {
        "activities": [
            _activity(logId=1, startTime="2026-03-01T13:30:00.000Z"),
            _activity(logId=2, startTime="2026-03-01T10:10:00.000Z"),
        ]
    }

    with patch.object(fitbit_utils.requests, "get", return_value=_resp(payload=payload)):
        found = provider.find_activity(datetime(2026, 3, 1, 10, 0), datetime(2026, 3, 1, 11, 0))

    assert found.external_id == "2"


def test_find_activity_filters_by_required_name_and_reuses_catalog(provider):
    catalog = [
        HealthActivity("1", "Run", datetime(2026, 3, 1, 10, 0)),
        HealthActivity("2", "Weights", datetime(2026, 3, 1, 10, 5), duration_ms=3_600_000),
    ]

    with patch.object(fitbit_utils.requests, "get") as get:
        found = provider.find_activity(
            datetime(2026, 3, 1, 10, 0),
            datetime(2026, 3, 1, 11, 0),
            required_activity_name="weights",
            activities=catalog,
        )

    get.assert_not_called()
    assert found.external_id == "2"


def test_find_activity_returns_none_without_match(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(payload={"activities": []})):
        assert provider.find_activity(datetime(2026, 3, 1, 10), datetime(2026, 3, 1, 11)) is None


# -- route / GPS ----------------------------------------------------------------


def test_get_route_parses_tcx_into_route_points(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(text=TCX)) as get:
        points = provider.get_route("42")

    assert get.call_args.args[0] == "https://api.fitbit.com/1/user/-/activities/42.tcx?includePartialTCX=true"
    assert points == [RoutePoint(40.1, -3.2, 650.5), RoutePoint(40.2, -3.3, None)]


def test_get_route_is_empty_on_failure_or_blank_id(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(status=500)):
        assert provider.get_route("42") == []
    assert provider.get_route("") == []


def test_has_gps_true_when_tcx_contains_positions(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(text=TCX)):
        assert provider.has_gps("42") is True


def test_has_gps_false_without_positions_or_on_bad_xml(provider):
    empty = "<TrainingCenterDatabase xmlns='http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2'/>"
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(text=empty)):
        assert provider.has_gps("42") is False
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(text="<not xml")):
        assert provider.has_gps("42") is False


def test_has_gps_strict_raises_neutral_error(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(status=503)):
        with pytest.raises(HealthUnavailableError):
            provider.has_gps("42", strict=True)


# -- sleep -----------------------------------------------------------------------


SLEEP_ENTRY = {
    "logId": 99,
    "dateOfSleep": "2026-03-02",
    "startTime": "2026-03-01T23:10:00.000",
    "endTime": "2026-03-02T06:50:00.000",
    "duration": 27_600_000,
    "efficiency": 93,
    "minutesAsleep": 420,
    "minutesAwake": 40,
    "minutesToFallAsleep": 5,
    "timeInBed": 460,
    "isMainSleep": True,
    "logType": "auto_detected",
    "levels": {
        "summary": {
            "deep": {"minutes": 80},
            "light": {"minutes": 250},
            "rem": {"minutes": 90},
            "wake": {"minutes": 40},
        }
    },
}


def test_list_sleep_maps_entries_to_sleep_sessions(provider):
    payload = {"sleep": [SLEEP_ENTRY]}

    with patch.object(fitbit_utils.requests, "get", return_value=_resp(payload=payload)) as get:
        sessions = provider.list_sleep("2026-03-03", limit=50)

    assert "sleep/list.json?beforeDate=2026-03-03&offset=0&limit=50&sort=desc" in get.call_args.args[0]
    assert sessions == [
        SleepSession(
            external_id="99",
            date="2026-03-02",
            start_time=datetime(2026, 3, 1, 23, 10),
            end_time=datetime(2026, 3, 2, 6, 50),
            duration_ms=27_600_000,
            efficiency=93,
            minutes_asleep=420,
            minutes_awake=40,
            minutes_to_fall_asleep=5,
            time_in_bed=460,
            minutes_deep=80,
            minutes_light=250,
            minutes_rem=90,
            minutes_wake=40,
            is_main_sleep=True,
            log_type="auto_detected",
        )
    ]


def test_list_sleep_skips_entries_without_log_id_and_tolerates_sparse_data(provider):
    payload = {"sleep": [{"dateOfSleep": "2026-03-01"}, {"logId": 5, "dateOfSleep": "2026-03-02"}]}

    with patch.object(fitbit_utils.requests, "get", return_value=_resp(payload=payload)):
        sessions = provider.list_sleep("2026-03-03")

    assert [s.external_id for s in sessions] == ["5"]
    assert sessions[0].minutes_deep == 0
    assert sessions[0].start_time is None


def test_get_sleep_for_date_uses_date_endpoint(provider):
    with patch.object(
        fitbit_utils.requests, "get", return_value=_resp(payload={"sleep": [SLEEP_ENTRY]})
    ) as get:
        sessions = provider.get_sleep_for_date("2026-03-02")

    assert get.call_args.args[0] == "https://api.fitbit.com/1.2/user/-/sleep/date/2026-03-02.json"
    assert sessions[0].external_id == "99"


def test_list_sleep_is_empty_on_http_error(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(status=500)):
        assert provider.list_sleep("2026-03-03") == []


# -- daily metrics ----------------------------------------------------------------


def _daily_get(url, headers=None, timeout=None):
    if "/activities/heart/date/" in url:
        return _resp(payload={"activities-heart": [
            {"dateTime": "2026-03-01", "value": {"restingHeartRate": 58}},
            {"dateTime": "2026-03-02", "value": {}},
        ]})
    resource = url.split("/activities/")[1].split("/date/")[0]
    values = {"steps": "1000", "floors": "4", "calories": "2400.0", "distance": "7.9"}
    if resource not in values:
        return _resp(status=500)
    return _resp(payload={f"activities-{resource}": [
        {"dateTime": "2026-03-01", "value": values[resource]},
        {"dateTime": "2026-03-02", "value": "0"},
    ]})


def test_get_daily_metrics_merges_resources_per_day(provider):
    with patch.object(fitbit_utils.requests, "get", side_effect=_daily_get):
        metrics = provider.get_daily_metrics("2026-03-01", "2026-03-02")

    by_date = {m.date: m for m in metrics}
    assert by_date["2026-03-01"] == DailyMetrics(
        date="2026-03-01",
        steps=1000,
        floors=4,
        calories_out=2400,
        distance_km=7,
        resting_heart_rate=58,
    )
    assert by_date["2026-03-02"].resting_heart_rate is None
    assert by_date["2026-03-02"].steps == 0


def test_get_daily_metrics_survives_a_failing_resource(provider):
    def flaky(url, headers=None, timeout=None):
        if "/activities/steps/" in url:
            raise requests.ConnectionError("boom")
        return _daily_get(url, headers, timeout)

    with patch.object(fitbit_utils.requests, "get", side_effect=flaky):
        metrics = provider.get_daily_metrics("2026-03-01", "2026-03-02")

    assert {m.date for m in metrics} == {"2026-03-01", "2026-03-02"}
    assert all(m.steps is None for m in metrics)


def test_get_daily_metrics_is_empty_when_nothing_is_reported(provider):
    with patch.object(fitbit_utils.requests, "get", return_value=_resp(status=500)):
        assert provider.get_daily_metrics("2026-03-01", "2026-03-02") == []


# -- auth ---------------------------------------------------------------------------


def test_build_authorize_url_contains_oauth_parameters(provider):
    url = provider.build_authorize_url("user-1")

    assert url.startswith("https://www.fitbit.com/oauth2/authorize?")
    assert "client_id=cid" in url
    assert "state=user-1" in url
    assert "scope=activity heartrate location profile sleep weight" in url
    assert "redirect_uri=http%3A%2F%2Fapi.test%2Fauth%2Ffitbit%2Fcallback" in url


def test_build_authorize_url_falls_back_to_deprecated_backend_host(provider, monkeypatch):
    monkeypatch.delenv("BACKEND_URL", raising=False)
    monkeypatch.setenv("BACKEND_HOST", "http://old.test")

    url = provider.build_authorize_url("user-1")

    assert "redirect_uri=http%3A%2F%2Fold.test%2Fauth%2Ffitbit%2Fcallback" in url


def test_backend_url_wins_over_deprecated_backend_host(provider, monkeypatch):
    monkeypatch.setenv("BACKEND_HOST", "http://old.test")

    url = provider.build_authorize_url("user-1")

    assert "api.test" in url and "old.test" not in url


def test_build_authorize_url_honours_explicit_redirect(provider):
    url = provider.build_authorize_url("s", redirect_uri="https://x.test/cb")

    assert "redirect_uri=https%3A%2F%2Fx.test%2Fcb" in url


def test_exchange_code_returns_neutral_tokens(provider):
    body = {"access_token": "a1", "refresh_token": "r1", "user_id": "ABC123", "expires_in": 28800, "scope": "activity"}

    with patch.object(fitbit_utils.requests, "post", return_value=_resp(payload=body)) as post:
        result = provider.exchange_code("the-code")

    assert post.call_args.args[0] == "https://api.fitbit.com/oauth2/token"
    assert post.call_args.kwargs["data"]["code"] == "the-code"
    assert post.call_args.kwargs["data"]["grant_type"] == "authorization_code"
    assert post.call_args.kwargs["headers"]["Authorization"].startswith("Basic ")
    assert result == HealthTokens("a1", "r1", "ABC123", 28800, "activity")


def test_exchange_code_failure_raises_neutral_error(provider):
    with patch.object(fitbit_utils.requests, "post", return_value=_resp(status=400)):
        with pytest.raises(HealthRequestRejectedError) as caught:
            provider.exchange_code("bad")

    assert caught.value.provider_status == 400


def test_exchange_code_unreachable_raises_unavailable(provider):
    with patch.object(fitbit_utils.requests, "post", side_effect=requests.ConnectionError):
        with pytest.raises(HealthUnavailableError):
            provider.exchange_code("c")


def test_exchange_code_invalid_body_raises_invalid_response(provider):
    with patch.object(fitbit_utils.requests, "post", return_value=_resp(payload={"access_token": "a"})):
        with pytest.raises(HealthResponseInvalidError):
            provider.exchange_code("c")


def test_refresh_access_token_rotates_and_persists_tokens(db, tokens, provider):
    body = {"access_token": "new-a", "refresh_token": "new-r"}

    with patch.object(fitbit_utils.requests, "post", return_value=_resp(payload=body)):
        assert provider.refresh_access_token() == "new-a"

    db.refresh(tokens)
    assert (tokens.fitbit_access_token, tokens.fitbit_refresh_token) == ("new-a", "new-r")


def test_refresh_access_token_strict_invalid_grant_requires_reauth(db, tokens, provider):
    rejected = _resp(status=400, payload={"error": "invalid_grant"})

    with patch.object(fitbit_utils.requests, "post", return_value=rejected):
        with pytest.raises(HealthReauthRequiredError) as caught:
            provider.refresh_access_token(strict=True)

    assert caught.value.provider_status == 400
    db.refresh(tokens)
    assert tokens.fitbit_refresh_token is None


def test_refresh_access_token_non_strict_returns_none_on_failure(provider):
    with patch.object(fitbit_utils.requests, "post", return_value=_resp(status=500)):
        assert provider.refresh_access_token() is None


def test_revoke_posts_token_with_basic_auth(provider):
    with patch.object(fitbit_utils.requests, "post", return_value=_resp(status=200)) as post:
        assert provider.revoke("tok") is True

    assert post.call_args.args[0] == "https://api.fitbit.com/oauth2/revoke"
    assert post.call_args.kwargs["data"] == {"token": "tok"}
    assert post.call_args.kwargs["headers"]["Authorization"].startswith("Basic ")


def test_revoke_is_false_on_failure_and_never_raises(provider):
    with patch.object(fitbit_utils.requests, "post", return_value=_resp(status=401)):
        assert provider.revoke("tok") is False
    with patch.object(fitbit_utils.requests, "post", side_effect=requests.Timeout):
        assert provider.revoke("tok") is False
