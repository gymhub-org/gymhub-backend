"""GoogleHealthProvider against mocked HTTP built from the anonymized fixtures."""
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from app import models
from app.health import (
    GoogleHealthProvider,
    HealthRateLimitedError,
    HealthReauthRequiredError,
    HealthRequestRejectedError,
    HealthResponseInvalidError,
    HealthUnavailableError,
    get_health_provider,
)
from app.health import google_health, tcx

FIXTURES = Path(__file__).parent / "fixtures" / "google_health"


def fixture(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class FakeResponse:
    def __init__(self, status=200, body=None, text=None, headers=None):
        self.status_code = status
        self._body = body
        self.text = text if text is not None else json.dumps(body)
        self.headers = headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeHttp:
    """Routes ``requests.request`` calls; ``routes`` maps a matcher to a response."""

    def __init__(self):
        self.calls = []
        self.routes = []

    def on(self, method, needle, response):
        self.routes.append((method, needle, response))

    def __call__(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        matching = [r for r in self.routes if r[0] == method and r[1] in url]
        if matching:  # the most specific route wins
            response = max(matching, key=lambda r: len(r[1]))[2]
            return response(kwargs) if callable(response) else response
        raise AssertionError(f"unexpected request {method} {url}")

    def urls(self, needle):
        return [c for c in self.calls if needle in c[1]]


@pytest.fixture
def http(monkeypatch):
    fake = FakeHttp()
    monkeypatch.setattr("app.health.google_http.requests.request", fake)
    return fake


@pytest.fixture(autouse=True)
def _google_settings(monkeypatch):
    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_HEALTH_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("BACKEND_URL", "https://gymhub.example.com")


@pytest.fixture
def tokens(db):
    user = models.User(email="g@test.com", name="G")
    db.add(user)
    db.commit()
    row = models.UserTokens(
        user_id=user.id,
        health_user_id="9000000000000000002",
        health_access_token="access-1",
        health_refresh_token="refresh-1",
        health_token_expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def provider(db, tokens):
    return GoogleHealthProvider(db, tokens)


def body(name):
    return FakeResponse(200, fixture(name)["body"])


# -- Factory -----------------------------------------------------------------


def test_factory_builds_google_provider(db, tokens):
    assert isinstance(get_health_provider(db, tokens, "google"), GoogleHealthProvider)


# -- Auth --------------------------------------------------------------------


def test_authorize_url_requests_offline_access_and_all_scopes(provider):
    url = provider.build_authorize_url("signed-state", "https://cb.example.com/auth/health/callback")
    query = parse_qs(urlparse(url).query)
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert query["client_id"] == ["client-id"]
    assert query["state"] == ["signed-state"]
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert "include_granted_scopes" not in query
    assert query["redirect_uri"] == ["https://cb.example.com/auth/health/callback"]
    scopes = query["scope"][0].split(" ")
    assert fixture("00_token_meta")["requested_scopes"] == scopes


def test_exchange_code_returns_tokens_and_identity(provider, http):
    http.on(
        "POST",
        "oauth2.googleapis.com/token",
        FakeResponse(
            200,
            {
                "access_token": "a",
                "refresh_token": "r",
                "expires_in": 3599,
                "scope": " ".join(fixture("00_token_meta")["granted_scopes"]),
            },
        ),
    )
    http.on("GET", "/identity", body("01_identity"))

    result = provider.exchange_code("the-code", "https://cb.example.com/cb")

    assert (result.access_token, result.refresh_token, result.expires_in) == ("a", "r", 3599)
    assert result.provider_user_id == "9000000000000000002"
    assert result.legacy_user_id == "XXXXX1"
    assert "googlehealth.sleep.readonly" in result.scopes
    sent = http.urls("oauth2.googleapis.com/token")[0][2]["data"]
    assert sent["code"] == "the-code" and sent["grant_type"] == "authorization_code"


def test_exchange_code_without_refresh_token_is_reauth(provider, http):
    http.on("POST", "oauth2.googleapis.com/token", FakeResponse(200, {"access_token": "a"}))
    with pytest.raises(HealthResponseInvalidError):
        provider.exchange_code("c")


def test_expired_token_is_refreshed_and_persisted(db, tokens, provider, http):
    tokens.health_token_expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    http.on(
        "POST",
        "oauth2.googleapis.com/token",
        FakeResponse(200, {"access_token": "access-2", "expires_in": 3600}),
    )
    http.on("GET", "/identity", body("01_identity"))

    assert provider.refresh_access_token() == "access-2"

    db.refresh(tokens)
    assert tokens.health_access_token == "access-2"
    assert tokens.health_refresh_token == "refresh-1"
    assert tokens.health_token_expires_at > datetime.utcnow() + timedelta(minutes=30)
    assert http.urls("oauth2.googleapis.com/token")[0][2]["data"]["grant_type"] == "refresh_token"


def test_invalid_grant_requires_reauth(provider, http):
    http.on(
        "POST",
        "oauth2.googleapis.com/token",
        FakeResponse(400, {"error": "invalid_grant"}),
    )
    with pytest.raises(HealthReauthRequiredError):
        provider.refresh_access_token(strict=True)
    assert provider.refresh_access_token() is None


def test_revoke(provider, http):
    http.on("POST", "oauth2.googleapis.com/revoke", FakeResponse(200, {}))
    assert provider.revoke("t") is True
    http.routes.clear()
    http.on("POST", "oauth2.googleapis.com/revoke", FakeResponse(400, {}))
    assert provider.revoke("t") is False


def test_401_triggers_one_refresh_then_retries(db, tokens, provider, http):
    answers = iter([FakeResponse(401, {"error": {"status": "UNAUTHENTICATED"}}), FakeResponse(200, {"dataPoints": fixture("03_exercise_list_page2")["body"]["dataPoints"]})])
    http.on("GET", "dataTypes/exercise/dataPoints", lambda kw: next(answers))
    http.on(
        "POST",
        "oauth2.googleapis.com/token",
        FakeResponse(200, {"access_token": "access-2", "expires_in": 3600}),
    )
    assert provider.list_activities(days=30, strict=True)
    assert len(http.urls("oauth2.googleapis.com/token")) == 1


# -- Activities ----------------------------------------------------------------


def activities_http(http):
    """Serve the two captured exercise pages, chained by the first page's token."""
    page1 = fixture("02_exercise_list_page1")["body"]
    page2 = {k: v for k, v in fixture("03_exercise_list_page2")["body"].items() if k != "nextPageToken"}
    pages = {None: FakeResponse(200, page1), page1["nextPageToken"]: FakeResponse(200, page2)}
    http.on("GET", "dataTypes/exercise/dataPoints", lambda kw: pages[kw["params"].get("pageToken")])


def test_list_activities_follows_pages_and_maps_fields(provider, http):
    page1 = fixture("02_exercise_list_page1")["body"]
    activities_http(http)

    activities = provider.list_activities(days=30, strict=True)

    total = len(page1["dataPoints"]) + len(fixture("03_exercise_list_page2")["body"]["dataPoints"])
    assert len(activities) == total
    assert activities == sorted(activities, key=lambda a: a.start_time)
    first = next(a for a in activities if a.external_id == "9000000000000000001")
    assert first.name == "Fake name 1"
    assert first.start_time == datetime(2026, 1, 30, 16, 29, 5, 770000)
    assert first.duration_ms == 2344161
    assert first.distance_km == pytest.approx(1.042194)
    assert first.calories == 0 and first.avg_heart_rate == 0
    request = http.urls("dataTypes/exercise")[0][2]["params"]
    assert request["pageSize"] == 25
    assert "civil_start_time >=" in request["filter"]


def test_list_activities_after_filters_older_points(provider, http):
    page1 = fixture("02_exercise_list_page1")["body"]
    http.on("GET", "dataTypes/exercise/dataPoints", FakeResponse(200, {"dataPoints": page1["dataPoints"]}))
    cutoff = datetime(2026, 1, 30, 0, 0)
    result = provider.list_activities(after=cutoff, strict=True)
    assert result and all(a.start_time > cutoff for a in result)


def test_metrics_summary_mapping(provider, http):
    point = {
        "name": "users/1/dataTypes/exercise/dataPoints/77",
        "exercise": {
            "interval": {
                "startTime": "2026-02-01T10:00:00Z",
                "startUtcOffset": "3600s",
                "endTime": "2026-02-01T11:00:00Z",
                "endUtcOffset": "3600s",
            },
            "exerciseType": "RUNNING",
            "activeDuration": "3300s",
            "metricsSummary": {
                "caloriesKcal": 512,
                "distanceMillimeters": 8500000,
                "averageHeartRateBeatsPerMinute": "151",
                "elevationGainMillimeters": 42000,
                "heartRateZoneDurations": {
                    "lightTime": "600s",
                    "moderateTime": "1200s",
                    "vigorousTime": "900s",
                    "peakTime": "180s",
                },
            },
        },
    }
    http.on("GET", "dataTypes/exercise/dataPoints", FakeResponse(200, {"dataPoints": [point]}))

    activity = provider.list_activities(strict=True)[0]

    assert activity.name == "Running"
    assert activity.duration_ms == 3_300_000
    assert activity.calories == 512
    assert activity.avg_heart_rate == 151
    assert activity.distance_km == 8.5
    assert activity.elevation_gain_m == 42.0
    assert (activity.zone_minutes.fat_burn, activity.zone_minutes.cardio, activity.zone_minutes.peak) == (20, 15, 3)


def test_find_activity_picks_closest_start_within_window(provider, http):
    activities_http(http)
    page1 = fixture("02_exercise_list_page1")["body"]["dataPoints"][0]
    start = datetime(2026, 1, 30, 16, 29)
    found = provider.find_activity(start, start + timedelta(minutes=39), strict=True)
    assert found is not None and found.external_id == "9000000000000000001"
    assert provider.find_activity(datetime(2020, 1, 1), datetime(2020, 1, 1, 1), strict=True) is None
    assert page1


def test_find_activity_respects_required_name(provider, http):
    activities_http(http)
    start = datetime(2026, 1, 30, 16, 29)
    assert provider.find_activity(start, start + timedelta(hours=1), "swimming", strict=True) is None


# -- Routes ---------------------------------------------------------------------

TCX_WITH_GPS = """<?xml version="1.0"?>
<TrainingCenterDatabase xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2">
 <Activities><Activity Sport="Running"><Lap StartTime="2026-01-30T17:29:05.770+01:00"><Track>
  <Trackpoint><Time>2026-01-30T17:29:05.770+01:00</Time>
   <Position><LatitudeDegrees>40.4168</LatitudeDegrees><LongitudeDegrees>-3.7038</LongitudeDegrees></Position>
   <AltitudeMeters>650.5</AltitudeMeters></Trackpoint>
  <Trackpoint><Time>2026-01-30T17:29:06.770+01:00</Time></Trackpoint>
  <Trackpoint><Time>2026-01-30T17:29:07.770+01:00</Time>
   <Position><LatitudeDegrees>40.4169</LatitudeDegrees><LongitudeDegrees>-3.7039</LongitudeDegrees></Position></Trackpoint>
 </Track></Lap></Activity></Activities></TrainingCenterDatabase>"""


def test_tcx_parser_extracts_positions_and_skips_empty_trackpoints():
    points = tcx.parse_route(TCX_WITH_GPS)
    assert [(p.lat, p.lon, p.ele) for p in points] == [
        (40.4168, -3.7038, 650.5),
        (40.4169, -3.7039, None),
    ]


@pytest.mark.parametrize("name", ["04_exercise_tcx_attempt1", "10_exercise_tcx_partial"])
def test_real_tcx_without_gps_has_no_route(name):
    assert tcx.parse_route(fixture(name)["body_text"]) == []


def test_tcx_parser_rejects_garbage():
    assert tcx.parse_route("not xml") == []


def test_get_route_requests_tcx_export(provider, http):
    http.on("GET", ":exportExerciseTcx", FakeResponse(200, text=TCX_WITH_GPS))
    assert len(provider.get_route("77")) == 2
    url, kwargs = http.calls[0][1], http.calls[0][2]
    assert url.endswith("/dataTypes/exercise/dataPoints/77:exportExerciseTcx")
    assert kwargs["params"] == {"alt": "media", "partialData": "true"}


def test_has_gps_checks_positions_not_status(provider, http):
    http.on("GET", ":exportExerciseTcx", FakeResponse(200, text=fixture("04_exercise_tcx_attempt1")["body_text"]))
    assert provider.has_gps("1") is False
    http.routes.clear()
    http.on("GET", ":exportExerciseTcx", FakeResponse(200, text=TCX_WITH_GPS))
    assert provider.has_gps("1") is True


def test_has_gps_false_when_location_scope_missing(provider, http):
    http.on("GET", ":exportExerciseTcx", FakeResponse(403, {"error": {"status": "PERMISSION_DENIED"}}))
    assert provider.has_gps("1") is False
    with pytest.raises(HealthRequestRejectedError) as info:
        provider.has_gps("1", strict=True)
    assert info.value.code == "GOOGLE_HEALTH_SCOPE_MISSING"


# -- Sleep ----------------------------------------------------------------------


def test_list_sleep_maps_stages_and_derives_efficiency(provider, http):
    http.on("GET", "dataTypes/sleep/dataPoints", FakeResponse(200, {"dataPoints": fixture("11_sleep_list_page1")["body"]["dataPoints"]}))

    sessions = provider.list_sleep("2026-02-01", limit=100)

    assert sessions == sorted(sessions, key=lambda s: s.end_time, reverse=True)
    top = sessions[0]
    assert top.external_id == "900000000000000058"
    assert top.minutes_asleep == 420 and top.minutes_awake == 13
    assert top.time_in_bed == 433 and top.duration_ms == 433 * 60000
    assert (top.minutes_deep, top.minutes_light, top.minutes_rem, top.minutes_wake) == (92, 282, 46, 13)
    assert top.efficiency == round(100 * 420 / 433)
    assert top.minutes_to_fall_asleep == 0
    assert top.is_main_sleep is True and top.log_type == "stages"
    assert top.date == top.end_time.strftime("%Y-%m-%d")
    assert "civil_end_time <" in http.urls("sleep")[0][2]["params"]["filter"]


def test_get_sleep_for_date_filters_one_day(provider, http):
    http.on("GET", "dataTypes/sleep/dataPoints", FakeResponse(200, {"dataPoints": []}))
    assert provider.get_sleep_for_date("2026-01-31") == []
    flt = http.calls[0][2]["params"]["filter"]
    assert '>= "2026-01-31"' in flt and '< "2026-02-01"' in flt


# -- Daily metrics -----------------------------------------------------------


def _sedentary(duration):
    point = {
        "civilStartTime": {"date": {"year": 2026, "month": 1, "day": 30}},
        "sedentaryPeriod": {"durationSum": duration},
    }
    return FakeResponse(200, {"rollupDataPoints": [point]})


def test_daily_metrics_compose_rollups(provider, http):
    http.on("POST", "steps/dataPoints:dailyRollUp", body("13_rollup_steps"))
    http.on("POST", "distance/dataPoints:dailyRollUp", body("14_rollup_distance"))
    http.on("POST", "total-calories/dataPoints:dailyRollUp", body("15_rollup_total-calories"))
    http.on("POST", "floors/dataPoints:dailyRollUp", body("16_rollup_floors"))
    http.on("POST", "active-minutes/dataPoints:dailyRollUp", body("18_rollup_active-minutes"))
    http.on("POST", "sedentary-period/dataPoints:dailyRollUp", _sedentary("36030s"))
    http.on(
        "GET",
        "daily-resting-heart-rate/dataPoints",
        FakeResponse(
            200,
            {
                "dataPoints": [
                    {"dailyRestingHeartRate": {"date": {"year": 2026, "month": 1, "day": 30}, "beatsPerMinute": "58"}}
                ]
            },
        ),
    )

    metrics = {m.date: m for m in provider.get_daily_metrics("2026-01-24", "2026-01-30")}

    day = metrics["2026-01-30"]
    assert day.steps == 3520
    assert day.floors == 1
    assert day.distance_km == pytest.approx(2.377049)
    assert day.calories_out == 2701
    assert day.minutes_lightly_active == 99
    assert day.resting_heart_rate == 58
    assert day.minutes_sedentary == 600
    request = http.urls("steps/dataPoints:dailyRollUp")[0][2]["json"]
    assert request["range"]["start"]["date"] == {"year": 2026, "month": 1, "day": 24}
    assert request["range"]["end"]["date"] == {"year": 2026, "month": 1, "day": 31}
    assert request["windowSizeDays"] == 1


def test_daily_metrics_survive_one_failing_type(provider, http):
    http.on("POST", "steps/dataPoints:dailyRollUp", body("13_rollup_steps"))
    for name in ("distance", "total-calories", "floors", "active-minutes", "sedentary-period"):
        http.on("POST", f"{name}/dataPoints:dailyRollUp", FakeResponse(500, {}))
    http.on("GET", "daily-resting-heart-rate/dataPoints", FakeResponse(500, {}))
    metrics = provider.get_daily_metrics("2026-01-24", "2026-01-30")
    assert metrics and all(m.steps is not None and m.floors is None for m in metrics)


# -- Error mapping ------------------------------------------------------------


@pytest.mark.parametrize(
    "response,error,code",
    [
        (FakeResponse(429, {}, headers={"Retry-After": "30"}), HealthRateLimitedError, "GOOGLE_HEALTH_RATE_LIMITED"),
        (FakeResponse(503, {}), HealthUnavailableError, "GOOGLE_HEALTH_UNAVAILABLE"),
        (FakeResponse(400, {"error": {"details": [{"reason": "ACCOUNT_NOT_LINKED"}]}}), HealthRequestRejectedError, "GOOGLE_HEALTH_ACCOUNT_NOT_LINKED"),
        (FakeResponse(404, {}), HealthRequestRejectedError, "GOOGLE_HEALTH_REJECTED"),
        (FakeResponse(403, {"error": {"status": "PERMISSION_DENIED", "details": [{"reason": "SERVICE_DISABLED"}]}}), HealthRequestRejectedError, "GOOGLE_HEALTH_API_DISABLED"),
        (FakeResponse(403, {"error": {"errors": [{"reason": "accessNotConfigured"}]}}), HealthRequestRejectedError, "GOOGLE_HEALTH_API_DISABLED"),
        (FakeResponse(403, {"error": {"details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}}), HealthRequestRejectedError, "GOOGLE_HEALTH_SCOPE_MISSING"),
        (FakeResponse(403, {"error": {"details": [{"reason": "ACCOUNT_NOT_LINKED"}]}}), HealthRequestRejectedError, "GOOGLE_HEALTH_ACCOUNT_NOT_LINKED"),
        (FakeResponse(403, {"error": {"details": [{"reason": "IAM_PERMISSION_DENIED"}]}}), HealthRequestRejectedError, "GOOGLE_HEALTH_REJECTED"),
        (FakeResponse(403, {"error": {"details": [{"reason": "MISSING_OAUTH_SCOPE"}]}}), HealthRequestRejectedError, "GOOGLE_HEALTH_SCOPE_MISSING"),
        (FakeResponse(403, {"error": {"details": [{"reason": "DISALLOWED_OAUTH_SCOPES"}]}}), HealthRequestRejectedError, "GOOGLE_HEALTH_REJECTED"),
        (FakeResponse(200, text="<html>"), HealthResponseInvalidError, "GOOGLE_HEALTH_RESPONSE_INVALID"),
    ],
)
def test_error_mapping(provider, http, response, error, code):
    http.on("GET", "dataTypes/exercise/dataPoints", response)
    with pytest.raises(error) as info:
        provider.list_activities(strict=True)
    assert info.value.code == code
    assert provider.list_activities() == []


def test_rate_limit_carries_retry_after(provider, http):
    http.on("GET", "dataTypes/exercise/dataPoints", FakeResponse(429, {}, headers={"Retry-After": "30"}))
    with pytest.raises(HealthRateLimitedError) as info:
        provider.list_activities(strict=True)
    assert info.value.rate_limit_reset_seconds == 30
    assert info.value.retryable is True


def test_network_timeout_maps_to_unavailable(provider, monkeypatch):
    import requests

    def boom(*args, **kwargs):
        raise requests.Timeout()

    monkeypatch.setattr("app.health.google_http.requests.request", boom)
    with pytest.raises(HealthUnavailableError):
        provider.list_activities(strict=True)


def test_missing_credentials_require_reauth(db, tokens):
    tokens.health_access_token = None
    tokens.health_refresh_token = None
    db.commit()
    with pytest.raises(HealthReauthRequiredError):
        GoogleHealthProvider(db, tokens).list_activities(strict=True)


def test_helpers_parse_google_units():
    assert google_health.parse_duration_seconds("2344.161s") == pytest.approx(2344.161)
    assert google_health.parse_duration_seconds(None) == 0
    assert google_health.parse_offset_seconds("3600s") == 3600


@pytest.mark.parametrize(
    "data_type,max_days",
    [
        ("steps", 90),
        ("floors", 90),
        ("distance", 90),
        ("sedentary-period", 90),
        ("total-calories", 14),
        ("active-minutes", 14),
    ],
)
def test_daily_rollups_split_long_ranges_at_the_api_limit(provider, http, data_type, max_days):
    http.on("POST", "dataPoints:dailyRollUp", FakeResponse(200, {}))
    http.on("GET", "daily-resting-heart-rate/dataPoints", FakeResponse(200, {}))

    provider.get_daily_metrics("2026-01-01", "2026-12-31")

    ranges = [
        tuple(date(**kwargs["json"]["range"][edge]["date"]) for edge in ("start", "end"))
        for _, _, kwargs in http.urls(f"/{data_type}/dataPoints:dailyRollUp")
    ]
    assert ranges[0][0] == date(2026, 1, 1)
    assert ranges[-1][1] == date(2027, 1, 1)
    assert all((end - start).days <= max_days for start, end in ranges)
    assert all(previous[1] == following[0] for previous, following in zip(ranges, ranges[1:]))
    assert len(ranges) == -(-365 // max_days)


def test_a_failing_window_keeps_the_other_windows(provider, http):
    def sedentary(kwargs):
        if kwargs["json"]["range"]["start"]["date"]["month"] == 1:
            return FakeResponse(500, {})
        return _sedentary("120s")

    http.on("POST", "dataPoints:dailyRollUp", FakeResponse(200, {}))
    http.on("POST", "sedentary-period/dataPoints:dailyRollUp", sedentary)
    http.on("GET", "daily-resting-heart-rate/dataPoints", FakeResponse(200, {}))

    metrics = provider.get_daily_metrics("2026-01-01", "2026-06-30")

    assert [m.minutes_sedentary for m in metrics] == [2]
