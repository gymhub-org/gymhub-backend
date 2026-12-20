"""Legacy Fitbit Web API adapter for :class:`HealthProvider`.

The Fitbit Web API is being shut down, but already-connected deployments keep
running through this adapter while the Google Health provider is built. It is
a thin mapping layer: HTTP, token rotation and pagination stay in
``app.fitbit_utils`` (single place that talks to ``api.fitbit.com``); this
module only converts Fitbit payloads to neutral DTOs and ``FitbitSyncFailure``
to neutral :mod:`app.health.errors` types. Delete it together with
``fitbit_utils`` once the legacy provider is retired.
"""
import base64
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional
from urllib.parse import quote

import requests
from sqlalchemy.orm import Session

from .. import fitbit_utils, models
from ..config import settings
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
    HealthRequestRejectedError,
    HealthResponseInvalidError,
    HealthUnavailableError,
    from_fitbit_failure,
)
from .provider import HealthProvider

logger = logging.getLogger(__name__)

FITBIT_AUTHORIZE_URL = "https://www.fitbit.com/oauth2/authorize"
FITBIT_REVOKE_URL = "https://api.fitbit.com/oauth2/revoke"
FITBIT_SCOPE = "activity heartrate location profile sleep weight"

# Fitbit time-series resource -> DailyMetrics field.
_DAILY_RESOURCES = {
    "steps": "steps",
    "floors": "floors",
    "calories": "calories_out",
    "distance": "distance_km",
    "minutesSedentary": "minutes_sedentary",
    "minutesLightlyActive": "minutes_lightly_active",
    "minutesFairlyActive": "minutes_fairly_active",
    "minutesVeryActive": "minutes_very_active",
}


@contextmanager
def _neutral_errors() -> Iterator[None]:
    """Re-raise legacy ``FitbitSyncFailure`` as the neutral error type."""
    try:
        yield
    except fitbit_utils.FitbitSyncFailure as failure:
        raise from_fitbit_failure(failure) from None


def _utc_naive(value: str) -> datetime:
    return (
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )


def _local_naive(value: Optional[str]) -> Optional[datetime]:
    """Parse a Fitbit sleep timestamp, dropping the offset without converting."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _to_activity(raw: dict) -> HealthActivity:
    azm = fitbit_utils.extract_azm(raw)
    return HealthActivity(
        external_id=str(raw.get("logId", "")),
        name=raw.get("activityName", "Unknown"),
        start_time=_utc_naive(raw["startTime"]),
        duration_ms=raw.get("duration", 0),
        calories=raw.get("calories", 0),
        avg_heart_rate=raw.get("averageHeartRate", 0),
        distance_km=raw.get("distance", 0.0),
        elevation_gain_m=raw.get("elevationGain", 0.0),
        has_gps=bool(raw.get("hasGps", False)),
        zone_minutes=ZoneMinutes(
            fat_burn=azm.get("fatBurnMinutes", 0),
            cardio=azm.get("cardioMinutes", 0),
            peak=azm.get("peakMinutes", 0),
        ),
        activity_type_id=raw.get("activityTypeId", 0),
    )


def _to_fitbit_stub(activity: HealthActivity) -> dict:
    """Minimal Fitbit-shaped dict so the legacy matcher can score a DTO."""
    return {
        "logId": activity.external_id,
        "activityName": activity.name,
        "startTime": activity.start_time.isoformat() + "Z",
        "duration": activity.duration_ms,
    }


def _to_sleep(raw: dict) -> Optional[SleepSession]:
    log_id = str(raw.get("logId", ""))
    if not log_id:
        return None
    summary = raw.get("levels", {}).get("summary", {})
    return SleepSession(
        external_id=log_id,
        date=raw.get("dateOfSleep", ""),
        start_time=_local_naive(raw.get("startTime")),
        end_time=_local_naive(raw.get("endTime")),
        duration_ms=raw.get("duration", 0),
        efficiency=raw.get("efficiency", 0),
        minutes_asleep=raw.get("minutesAsleep", 0),
        minutes_awake=raw.get("minutesAwake", 0),
        minutes_to_fall_asleep=raw.get("minutesToFallAsleep", 0),
        time_in_bed=raw.get("timeInBed", 0),
        minutes_deep=summary.get("deep", {}).get("minutes", 0),
        minutes_light=summary.get("light", {}).get("minutes", 0),
        minutes_rem=summary.get("rem", {}).get("minutes", 0),
        minutes_wake=summary.get("wake", {}).get("minutes", 0),
        is_main_sleep=bool(raw.get("isMainSleep", True)),
        log_type=raw.get("logType"),
    )


def _basic_auth_header() -> str:
    credentials = f"{fitbit_utils.FITBIT_CLIENT_ID}:{fitbit_utils.FITBIT_CLIENT_SECRET}"
    return "Basic " + base64.b64encode(credentials.encode()).decode()


def _default_redirect_uri() -> str:
    return os.getenv("FITBIT_REDIRECT_URI", f"{settings.BACKEND_URL}/auth/fitbit/callback")


class LegacyFitbitProvider(HealthProvider):
    """:class:`HealthProvider` backed by the Fitbit Web API (``fitbit_legacy``)."""

    name = "fitbit_legacy"

    def __init__(self, db: Session, user_tokens: models.UserTokens):
        self._db = db
        self._tokens = user_tokens

    def is_connected(self) -> bool:
        return bool(self._tokens.fitbit_access_token)

    # -- Authentication -----------------------------------------------------

    def build_authorize_url(self, state: str, redirect_uri: Optional[str] = None) -> str:
        encoded_redirect = quote(redirect_uri or _default_redirect_uri(), safe="")
        return (
            f"{FITBIT_AUTHORIZE_URL}?"
            f"response_type=code&"
            f"client_id={fitbit_utils.FITBIT_CLIENT_ID}&"
            f"redirect_uri={encoded_redirect}&"
            f"scope={FITBIT_SCOPE}&"
            f"state={state}"
        )

    def exchange_code(self, code: str, redirect_uri: Optional[str] = None) -> HealthTokens:
        headers = {
            "Authorization": _basic_auth_header(),
            "Content-Type": "application/x-www-form-urlencoded",
        }
        data = {
            "client_id": fitbit_utils.FITBIT_CLIENT_ID,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri or _default_redirect_uri(),
            "code": code,
        }
        try:
            response = requests.post(
                fitbit_utils.FITBIT_TOKEN_URL, headers=headers, data=data, timeout=10
            )
        except requests.Timeout:
            raise HealthUnavailableError(
                "fitbit_auth", "FITBIT_AUTH_TIMEOUT", 504, True
            ) from None
        except requests.RequestException:
            raise HealthUnavailableError(
                "fitbit_auth", "FITBIT_AUTH_UNAVAILABLE", 503, True
            ) from None

        if response.status_code != 200:
            logger.error("Fitbit token exchange failed", extra={"provider_status": response.status_code})
            if response.status_code >= 500 or response.status_code == 429:
                raise HealthUnavailableError(
                    "fitbit_auth", "FITBIT_AUTH_UNAVAILABLE", 503, True, response.status_code
                )
            raise HealthRequestRejectedError(
                "fitbit_auth", "FITBIT_AUTH_REJECTED", 400, False, response.status_code
            )

        try:
            body = response.json()
            access_token = body["access_token"]
            refresh_token = body["refresh_token"]
            if not isinstance(access_token, str) or not isinstance(refresh_token, str):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise HealthResponseInvalidError(
                "processing", "FITBIT_RESPONSE_INVALID", 502, False
            ) from None
        return HealthTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            provider_user_id=body.get("user_id"),
            expires_in=body.get("expires_in"),
            scopes=body.get("scope"),
        )

    def refresh_access_token(
        self, *, strict: bool = False, correlation_id: Optional[str] = None
    ) -> Optional[str]:
        with _neutral_errors():
            return fitbit_utils.refresh_fitbit_token(
                self._db, self._tokens, strict=strict, correlation_id=correlation_id
            )

    def revoke(self, token: str) -> bool:
        try:
            response = requests.post(
                FITBIT_REVOKE_URL,
                headers={
                    "Authorization": _basic_auth_header(),
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={"token": token},
                timeout=10,
            )
        except requests.RequestException:
            return False
        return response.status_code == 200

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
        with _neutral_errors():
            raw = fitbit_utils.get_fitbit_activities_range(
                self._db,
                self._tokens,
                days,
                strict=strict,
                correlation_id=correlation_id,
                processing_failures=processing_failures,
                after=after,
            )
        activities = []
        for item in raw:
            try:
                activities.append(_to_activity(item))
            except (KeyError, TypeError, ValueError):
                if processing_failures is not None:
                    processing_failures.append("FITBIT_ACTIVITY_PROCESSING_FAILED")
                elif strict:
                    raise HealthProcessingError(
                        "processing", "FITBIT_ACTIVITY_PROCESSING_FAILED", 500, False
                    ) from None
        return activities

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
        catalog = {a.external_id: a for a in activities} if activities is not None else None
        with _neutral_errors():
            raw = fitbit_utils.get_fitbit_activity(
                self._db,
                self._tokens,
                start_time,
                end_time,
                required_activity_name,
                strict=strict,
                correlation_id=correlation_id,
                activities=(
                    [_to_fitbit_stub(a) for a in activities] if activities is not None else None
                ),
            )
        if raw is None:
            return None
        if catalog is not None and str(raw["logId"]) in catalog:
            return catalog[str(raw["logId"])]
        return _to_activity(raw)

    def get_route(self, activity_id: str) -> list[RoutePoint]:
        points = fitbit_utils.get_fitbit_route(self._db, self._tokens, activity_id)
        return [RoutePoint(p["lat"], p["lon"], p.get("ele")) for p in points]

    def has_gps(
        self,
        activity_id: str,
        *,
        strict: bool = False,
        correlation_id: Optional[str] = None,
    ) -> bool:
        with _neutral_errors():
            return fitbit_utils.probe_has_gps(
                self._db,
                self._tokens,
                activity_id,
                strict=strict,
                correlation_id=correlation_id,
            )

    # -- Sleep --------------------------------------------------------------

    def list_sleep(self, before_date: str, limit: int = 100) -> list[SleepSession]:
        raw = fitbit_utils.get_sleep_list(self._db, self._tokens, before_date, limit=limit)
        return [s for s in (_to_sleep(entry) for entry in raw) if s is not None]

    def get_sleep_for_date(self, date_str: str) -> list[SleepSession]:
        raw = fitbit_utils.get_sleep_for_date(self._db, self._tokens, date_str)
        return [s for s in (_to_sleep(entry) for entry in raw) if s is not None]

    # -- Daily metrics ------------------------------------------------------

    def get_daily_metrics(self, from_date: str, to_date: str) -> list[DailyMetrics]:
        by_date: dict[str, dict[str, int]] = {}

        # One call per resource covers the whole range; a failing resource must
        # not discard the others.
        for resource, field in _DAILY_RESOURCES.items():
            try:
                rows = fitbit_utils.get_activity_time_series(
                    self._db, self._tokens, resource, from_date, to_date
                )
                for row in rows:
                    by_date.setdefault(row["dateTime"], {})[field] = int(float(row.get("value", 0)))
            except Exception as error:
                logger.warning("Time series fetch error for %s: %s", resource, error)

        try:
            resting = fitbit_utils.get_resting_hr_time_series(
                self._db, self._tokens, from_date, to_date
            )
            for date, rhr in resting.items():
                by_date.setdefault(date, {})["resting_heart_rate"] = rhr
        except Exception as error:
            logger.warning("Resting HR time series error: %s", error)

        return [DailyMetrics(date=date, **values) for date, values in sorted(by_date.items())]
