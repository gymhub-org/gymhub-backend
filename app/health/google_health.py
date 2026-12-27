"""Google Health API adapter for :class:`HealthProvider`.

Talks to ``health.googleapis.com/v4`` through :mod:`app.health.google_http`,
refreshes tokens against ``oauth2.googleapis.com`` and maps the responses to the
neutral DTOs. Field names come from the captured fixtures (see
``tests/fixtures/google_health``). Known differences from Fitbit:

* ``sleep`` has no ``efficiency``: it is derived as ``minutesAsleep / minutesInSleepPeriod``.
* Sedentary time comes from the ``sedentary-period`` roll-up, as a duration (``"3600s"``).
* ``dailyRollUp`` caps the range of one request (see ``_rollup_windows``).
* ``daily-resting-heart-rate`` does not support ``dailyRollUp``: it is read with ``list``.
* A 200 TCX export does not imply GPS; routes are checked for real positions.
"""
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterator, Optional
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from .. import clock, models
from ..config import settings
from ..log_safety import describe_error
from . import google_http as http
from .dto import (
    DailyMetrics,
    HealthActivity,
    HealthTokens,
    RoutePoint,
    SleepSession,
    ZoneMinutes,
)
from .errors import (
    HealthProcessingError,
    HealthProviderError,
    HealthReauthRequiredError,
    HealthResponseInvalidError,
)
from .provider import HealthProvider
from .tcx import parse_route

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPE_PREFIX = "https://www.googleapis.com/auth/googlehealth."
SCOPES = tuple(
    SCOPE_PREFIX + name
    for name in (
        "activity_and_fitness.readonly",
        "sleep.readonly",
        "health_metrics_and_measurements.readonly",
        "location.readonly",
    )
)
PAGE_SIZE = 25
MAX_PAGES = 100
TOKEN_SKEW = timedelta(seconds=60)
# Tolerance, in seconds, between a calendar workout start and a provider activity start.
MATCH_WINDOW_SECONDS = 10800


# -- Parsing helpers ----------------------------------------------------------


def parse_duration_seconds(value: Optional[str]) -> float:
    """Parse a protobuf duration string such as ``"2344.161s"`` (0 when absent)."""
    if not value:
        return 0.0
    try:
        return float(str(value).rstrip("s"))
    except ValueError:
        return 0.0


def parse_offset_seconds(value: Optional[str]) -> int:
    """Parse a UTC offset duration such as ``"3600s"`` (0 when absent)."""
    return int(parse_duration_seconds(value))


# Longest range one ``dailyRollUp`` request accepts, per data type.
_ROLLUP_MAX_DAYS = 90
_SHORT_ROLLUP_MAX_DAYS = {"active-minutes": 14, "total-calories": 14}


def _rollup_windows(data_type: str, start: date, end: date) -> Iterator[tuple[date, date]]:
    """Split ``[start, end)`` into consecutive ranges the API accepts for ``data_type``."""
    step = timedelta(days=_SHORT_ROLLUP_MAX_DAYS.get(data_type, _ROLLUP_MAX_DAYS))
    while start < end:
        window_end = min(start + step, end)
        yield start, window_end
        start = window_end


def _seconds_to_minutes(duration: str) -> int:
    """``"3600s"`` (the API's duration format) as whole minutes."""
    return round(float(duration.removesuffix("s")) / 60)


def _to_int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _utc_naive(value: str) -> datetime:
    return (
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )


def _local_naive(value: str, offset: Optional[str]) -> datetime:
    """Shift a UTC instant by its reported offset, so the result reads as local time."""
    return _utc_naive(value) + timedelta(seconds=parse_offset_seconds(offset))


def _resource_id(point: dict) -> str:
    return str(point.get("name", "")).rsplit("/", 1)[-1]


def _civil_date(value: dict) -> str:
    d = value["date"]
    return f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d}"


def _date_param(day: date) -> dict:
    return {"date": {"year": day.year, "month": day.month, "day": day.day}}


def _title(exercise_type: str) -> str:
    return exercise_type.replace("_", " ").title() if exercise_type else "Unknown"


def _to_activity(point: dict) -> HealthActivity:
    exercise = point["exercise"]
    interval = exercise["interval"]
    start = _utc_naive(interval["startTime"])
    metrics = exercise.get("metricsSummary", {})
    zones = metrics.get("heartRateZoneDurations", {})
    duration = parse_duration_seconds(exercise.get("activeDuration"))
    if not duration and interval.get("endTime"):
        duration = (_utc_naive(interval["endTime"]) - start).total_seconds()

    def minutes(key: str) -> int:
        return int(parse_duration_seconds(zones.get(key)) // 60)

    return HealthActivity(
        external_id=_resource_id(point),
        name=exercise.get("displayName") or _title(exercise.get("exerciseType", "")),
        start_time=start,
        duration_ms=int(duration * 1000),
        calories=_to_int(metrics.get("caloriesKcal")),
        avg_heart_rate=_to_int(metrics.get("averageHeartRateBeatsPerMinute")),
        distance_km=_to_int(metrics.get("distanceMillimeters")) / 1_000_000,
        elevation_gain_m=_to_int(metrics.get("elevationGainMillimeters")) / 1000,
        has_gps=False,
        zone_minutes=ZoneMinutes(
            fat_burn=minutes("moderateTime"),
            cardio=minutes("vigorousTime"),
            peak=minutes("peakTime"),
        ),
    )


def _to_sleep(point: dict) -> SleepSession:
    sleep = point["sleep"]
    interval = sleep["interval"]
    summary = sleep.get("summary", {})
    stage_minutes = {
        s.get("type"): _to_int(s.get("minutes")) for s in summary.get("stagesSummary", [])
    }
    in_period = _to_int(summary.get("minutesInSleepPeriod"))
    asleep = _to_int(summary.get("minutesAsleep"))
    end = _local_naive(interval["endTime"], interval.get("endUtcOffset"))
    return SleepSession(
        external_id=_resource_id(point),
        date=end.strftime("%Y-%m-%d"),
        start_time=_local_naive(interval["startTime"], interval.get("startUtcOffset")),
        end_time=end,
        duration_ms=in_period * 60000,
        efficiency=round(100 * asleep / in_period) if in_period else 0,
        minutes_asleep=asleep,
        minutes_awake=_to_int(summary.get("minutesAwake")),
        minutes_to_fall_asleep=_to_int(summary.get("minutesToFallAsleep")),
        time_in_bed=in_period,
        minutes_deep=stage_minutes.get("DEEP", 0),
        minutes_light=stage_minutes.get("LIGHT", 0),
        minutes_rem=stage_minutes.get("REM", 0),
        minutes_wake=stage_minutes.get("AWAKE", 0),
        is_main_sleep=bool(sleep.get("metadata", {}).get("mainSleep", True)),
        log_type=str(sleep.get("type", "")).lower() or None,
    )


# -- Provider ------------------------------------------------------------------


class GoogleHealthProvider(HealthProvider):
    """:class:`HealthProvider` backed by the Google Health API (``google``)."""

    name = "google"
    reports_gps_in_listing = False

    def __init__(self, db: Session, user_tokens: models.UserTokens):
        self._db = db
        self._tokens = user_tokens

    def is_connected(self) -> bool:
        return bool(self._tokens.health_refresh_token)

    # -- Authentication -----------------------------------------------------

    def build_authorize_url(self, state: str, redirect_uri: Optional[str] = None) -> str:
        query = urlencode(
            {
                "client_id": settings.GOOGLE_HEALTH_CLIENT_ID,
                "redirect_uri": redirect_uri or _default_redirect_uri(),
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "access_type": "offline",
                "prompt": "consent",
                # No include_granted_scopes: the login/Calendar grants would be merged into
                # this token, and the Google Health API refuses any token that carries
                # non-health scopes (403 DISALLOWED_OAUTH_SCOPES).
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def exchange_code(self, code: str, redirect_uri: Optional[str] = None) -> HealthTokens:
        payload = http.send_json(
            "POST",
            http.TOKEN_URL,
            stage=http.STAGE_AUTH,
            data={
                "code": code,
                "client_id": settings.GOOGLE_HEALTH_CLIENT_ID,
                "client_secret": settings.GOOGLE_HEALTH_CLIENT_SECRET,
                "redirect_uri": redirect_uri or _default_redirect_uri(),
                "grant_type": "authorization_code",
            },
        )
        access, refresh = payload.get("access_token"), payload.get("refresh_token")
        if not access or not refresh:
            raise HealthResponseInvalidError(
                http.STAGE_AUTH, http.CODE_RESPONSE_INVALID, 502, False
            )
        identity = http.send_json(
            "GET", f"{http.HEALTH_API_BASE}/identity", stage=http.STAGE_API, token=access
        )
        return HealthTokens(
            access_token=access,
            refresh_token=refresh,
            provider_user_id=identity.get("healthUserId"),
            legacy_user_id=identity.get("legacyUserId"),
            expires_in=payload.get("expires_in"),
            scopes=payload.get("scope"),
        )

    def refresh_access_token(
        self, *, strict: bool = False, correlation_id: Optional[str] = None
    ) -> Optional[str]:
        try:
            return self._refresh()
        except HealthProviderError:
            if strict:
                raise
            logger.warning("Google Health token refresh failed", extra={"correlation_id": correlation_id})
            return None

    def revoke(self, token: str) -> bool:
        try:
            http.send("POST", http.REVOKE_URL, stage=http.STAGE_AUTH, data={"token": token})
        except HealthProviderError:
            return False
        return True

    def _refresh(self) -> str:
        refresh_token = self._tokens.health_refresh_token
        if not refresh_token:
            raise HealthReauthRequiredError(http.STAGE_AUTH, http.CODE_REAUTH, 401, False)
        payload = http.send_json(
            "POST",
            http.TOKEN_URL,
            stage=http.STAGE_AUTH,
            data={
                "client_id": settings.GOOGLE_HEALTH_CLIENT_ID,
                "client_secret": settings.GOOGLE_HEALTH_CLIENT_SECRET,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        access = payload.get("access_token")
        if not access:
            raise HealthResponseInvalidError(http.STAGE_AUTH, http.CODE_RESPONSE_INVALID, 502, False)
        self._tokens.health_access_token = access
        if payload.get("refresh_token"):
            self._tokens.health_refresh_token = payload["refresh_token"]
        if payload.get("scope"):
            self._tokens.health_scopes = payload["scope"]
        expires_in = _to_int(payload.get("expires_in")) or 3600
        self._tokens.health_token_expires_at = clock.utcnow() + timedelta(seconds=expires_in)
        self._db.commit()
        return access

    def _access_token(self) -> str:
        expires_at = self._tokens.health_token_expires_at
        token = self._tokens.health_access_token
        if token and (expires_at is None or expires_at - TOKEN_SKEW > clock.utcnow()):
            return token
        return self._refresh()

    # -- Transport with token handling --------------------------------------

    def _request(self, method: str, path: str, *, stage: str, **kwargs):
        """Authenticated call; one token refresh and retry when the API answers 401."""
        url = f"{http.HEALTH_API_BASE}{path}"
        try:
            return http.send(method, url, stage=stage, token=self._access_token(), **kwargs)
        except HealthReauthRequiredError:
            if not self._tokens.health_refresh_token:
                raise
        return http.send(method, url, stage=stage, token=self._refresh(), **kwargs)

    def _json(self, method: str, path: str, *, stage: str, **kwargs) -> dict:
        response = self._request(method, path, stage=stage, **kwargs)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise HealthResponseInvalidError(stage, http.CODE_RESPONSE_INVALID, 502, False)
        return payload

    def _pages(self, path: str, key: str, params: dict, *, stage: str) -> Iterator[dict]:
        """Yield every item of a paginated list, always following ``nextPageToken``."""
        params = dict(params)
        for _ in range(MAX_PAGES):
            payload = self._json("GET", path, stage=stage, params=params)
            yield from payload.get(key, [])
            token = payload.get("nextPageToken")
            if not token:
                return
            params["pageToken"] = token
        logger.warning("Google Health pagination stopped at %d pages", MAX_PAGES)

    @staticmethod
    def _degrade(strict: bool, action: Callable[[], list], stage: str) -> list:
        """Run ``action``; outside strict mode a provider failure becomes an empty result."""
        try:
            return action()
        except HealthProviderError as error:
            if strict:
                raise
            logger.warning("Google Health %s failed (%s)", stage, error.code)
            return []

    # -- Workouts -----------------------------------------------------------

    def list_activities(
        self,
        days: int = 30,
        *,
        after: Optional[datetime] = None,
        strict: bool = False,
        correlation_id: Optional[str] = None,
        processing_failures: Optional[list] = None,
    ) -> list[HealthActivity]:
        since = after or (clock.utcnow() - timedelta(days=days))

        def fetch() -> list[HealthActivity]:
            params = {
                "pageSize": PAGE_SIZE,
                "filter": f'exercise.interval.civil_start_time >= "{since.date().isoformat()}"',
            }
            result = []
            for point in self._pages("/dataTypes/exercise/dataPoints", "dataPoints", params, stage=http.STAGE_API):
                try:
                    activity = _to_activity(point)
                except (KeyError, TypeError, ValueError):
                    if strict:
                        raise HealthProcessingError(
                            "processing", "GOOGLE_HEALTH_ACTIVITY_PROCESSING_FAILED", 500, False
                        ) from None
                    if processing_failures is not None:
                        processing_failures.append(_resource_id(point))
                    continue
                if after is None or activity.start_time > after:
                    result.append(activity)
            return sorted(result, key=lambda a: a.start_time)

        return self._degrade(strict, fetch, "activities")

    def find_activity(
        self,
        start_time: datetime,
        end_time: datetime,
        required_activity_name: Optional[str] = None,
        *,
        strict: bool = False,
        correlation_id: Optional[str] = None,
        activities: Optional[list[HealthActivity]] = None,
    ) -> Optional[HealthActivity]:
        if activities is None:
            activities = self.list_activities(
                days=1,
                after=start_time - timedelta(days=1),
                strict=strict,
                correlation_id=correlation_id,
            )
        mid_workout = start_time + (end_time - start_time) / 2
        matches = []
        for activity in activities:
            activity_end = activity.start_time + timedelta(milliseconds=activity.duration_ms)
            start_delta = abs((activity.start_time - start_time).total_seconds())
            if start_delta >= MATCH_WINDOW_SECONDS and not (
                activity.start_time <= mid_workout <= activity_end
            ):
                continue
            if required_activity_name and required_activity_name.lower() not in activity.name.lower():
                continue
            matches.append((start_delta, activity))
        return min(matches, key=lambda m: m[0])[1] if matches else None

    def get_route(self, activity_id: str) -> list[RoutePoint]:
        try:
            return self._fetch_route(activity_id)
        except HealthProviderError:
            return []

    def has_gps(
        self,
        activity_id: str,
        *,
        strict: bool = False,
        correlation_id: Optional[str] = None,
    ) -> bool:
        try:
            return bool(self._fetch_route(activity_id))
        except HealthProviderError:
            if strict:
                raise
            return False

    def _fetch_route(self, activity_id: str) -> list[RoutePoint]:
        response = self._request(
            "GET",
            f"/dataTypes/exercise/dataPoints/{activity_id}:exportExerciseTcx",
            stage=http.STAGE_API,
            params={"alt": "media", "partialData": "true"},
        )
        return parse_route(response.text)

    # -- Sleep --------------------------------------------------------------

    def list_sleep(self, before_date: str, limit: int = 100) -> list[SleepSession]:
        return self._sleep(f'sleep.interval.civil_end_time < "{before_date}"', limit)

    def get_sleep_for_date(self, date_str: str) -> list[SleepSession]:
        next_day = (date.fromisoformat(date_str) + timedelta(days=1)).isoformat()
        return self._sleep(
            f'sleep.interval.civil_end_time >= "{date_str}" '
            f'AND sleep.interval.civil_end_time < "{next_day}"',
            limit=100,
        )

    def _sleep(self, flt: str, limit: int) -> list[SleepSession]:
        def fetch() -> list[SleepSession]:
            sessions: list[SleepSession] = []
            params = {"pageSize": PAGE_SIZE, "filter": flt}
            for point in self._pages("/dataTypes/sleep/dataPoints", "dataPoints", params, stage=http.STAGE_API):
                try:
                    sessions.append(_to_sleep(point))
                except (KeyError, TypeError, ValueError):
                    logger.warning("Skipping unparsable Google Health sleep point")
            sessions.sort(key=lambda s: s.end_time, reverse=True)
            return sessions[:limit]

        return self._degrade(False, fetch, "sleep")

    # -- Daily metrics ------------------------------------------------------

    def get_daily_metrics(self, from_date: str, to_date: str) -> list[DailyMetrics]:
        start = date.fromisoformat(from_date)
        end = date.fromisoformat(to_date) + timedelta(days=1)  # the API range end is exclusive
        by_date: dict[str, dict[str, float]] = {}

        def put(day: str, field: str, value) -> None:
            by_date.setdefault(day, {})[field] = value

        def rollup(data_type: str, reader: Callable[[dict, str], None]) -> None:
            for window_start, window_end in _rollup_windows(data_type, start, end):
                body = {
                    "range": {"start": _date_param(window_start), "end": _date_param(window_end)},
                    "windowSizeDays": 1,
                }
                try:
                    while True:
                        payload = self._json(
                            "POST", f"/dataTypes/{data_type}/dataPoints:dailyRollUp",
                            stage=http.STAGE_API, json=body,
                        )
                        for point in payload.get("rollupDataPoints", []):
                            reader(point, _civil_date(point["civilStartTime"]))
                        if not payload.get("nextPageToken"):
                            break
                        body = {**body, "pageToken": payload["nextPageToken"]}
                except (HealthProviderError, KeyError, TypeError, ValueError) as error:
                    logger.warning(
                        "Google Health %s roll-up from %s failed: %s", data_type, window_start, describe_error(error)
                    )

        rollup("steps", lambda p, d: put(d, "steps", _to_int(p["steps"]["countSum"])))
        rollup("floors", lambda p, d: put(d, "floors", _to_int(p["floors"]["countSum"])))
        rollup(
            "total-calories",
            lambda p, d: put(d, "calories_out", _to_int(p["totalCalories"]["kcalSum"])),
        )
        rollup(
            "distance",
            lambda p, d: put(d, "distance_km", _to_int(p["distance"]["millimetersSum"]) / 1_000_000),
        )

        levels = {"LIGHT": "minutes_lightly_active", "MODERATE": "minutes_fairly_active", "VIGOROUS": "minutes_very_active"}

        def active_minutes(point: dict, day: str) -> None:
            for entry in point["activeMinutes"]["activeMinutesRollupByActivityLevel"]:
                field = levels.get(entry.get("activityLevel"))
                if field:
                    put(day, field, _to_int(entry.get("activeMinutesSum")))

        rollup("active-minutes", active_minutes)
        rollup(
            "sedentary-period",
            lambda p, d: put(d, "minutes_sedentary", _seconds_to_minutes(p["sedentaryPeriod"]["durationSum"])),
        )
        self._resting_heart_rate(start, end, put)
        return [DailyMetrics(date=day, **values) for day, values in sorted(by_date.items())]

    def _resting_heart_rate(self, start: date, end: date, put) -> None:
        flt = (
            f'daily_resting_heart_rate.date >= "{start.isoformat()}" '
            f'AND daily_resting_heart_rate.date < "{end.isoformat()}"'
        )
        try:
            for point in self._pages(
                "/dataTypes/daily-resting-heart-rate/dataPoints",
                "dataPoints",
                {"pageSize": PAGE_SIZE, "filter": flt},
                stage=http.STAGE_API,
            ):
                value = point["dailyRestingHeartRate"]
                put(_civil_date(value), "resting_heart_rate", _to_int(value["beatsPerMinute"]))
        except (HealthProviderError, KeyError, TypeError) as error:
            logger.warning("Google Health resting heart rate failed: %s", describe_error(error))


def _default_redirect_uri() -> str:
    return f"{settings.BACKEND_URL.rstrip('/')}/auth/health/callback"
