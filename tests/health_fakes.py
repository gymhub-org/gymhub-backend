"""In-memory health provider for router tests.

``FakeHealthProvider`` is registered under the name ``fake`` and selected through
``HEALTH_PROVIDER`` by the autouse fixture in ``conftest.py``. Data methods return
empty results; tests patch the ones they need with :func:`patch_provider`, passing
Fitbit-shaped dicts that are converted to the neutral DTOs.
"""
from datetime import datetime, timezone
from unittest.mock import patch

from app.health import HealthProvider, ZoneMinutes
from app.health.dto import HealthActivity, RoutePoint

_UNSET = object()


class FakeHealthProvider(HealthProvider):
    name = "fake"

    def __init__(self, db, tokens):
        self._db = db
        self._tokens = tokens

    def is_connected(self) -> bool:
        return bool(
            self._tokens
            and (self._tokens.health_refresh_token or self._tokens.fitbit_access_token)
        )

    def build_authorize_url(self, state, redirect_uri=None):
        raise NotImplementedError

    def exchange_code(self, code, redirect_uri=None):
        raise NotImplementedError

    def refresh_access_token(self, *, strict=False, correlation_id=None):
        return None

    def revoke(self, token) -> bool:
        return True

    def list_activities(self, days=30, *, after=None, strict=False, correlation_id=None,
                        processing_failures=None):
        return []

    def find_activity(self, start_time, end_time, required_activity_name=None, *, strict=False,
                      correlation_id=None, activities=None):
        return None

    def get_route(self, activity_id):
        return []

    def has_gps(self, activity_id, *, strict=False, correlation_id=None) -> bool:
        return False

    def list_sleep(self, before_date, limit=100):
        return []

    def get_sleep_for_date(self, date_str):
        return []

    def get_daily_metrics(self, from_date, to_date):
        return []


def _extract_azm(raw: dict) -> dict:
    azm = raw.get("activeZoneMinutes", {})
    if isinstance(azm, dict) and "minutesInHeartRateZones" in azm:
        zones = {z["type"]: z["minutes"] for z in azm.get("minutesInHeartRateZones", [])}
        return {
            "fatBurnMinutes": zones.get("FAT_BURN", 0),
            "cardioMinutes": zones.get("CARDIO", 0),
            "peakMinutes": zones.get("PEAK", 0),
        }
    if isinstance(azm, dict) and any(
        k in azm for k in ("fatBurnMinutes", "cardioMinutes", "peakMinutes")
    ):
        return {
            "fatBurnMinutes": azm.get("fatBurnMinutes", 0),
            "cardioMinutes": azm.get("cardioMinutes", 0),
            "peakMinutes": azm.get("peakMinutes", 0),
        }
    return {
        "fatBurnMinutes": raw.get("fatBurnMinutes", 0),
        "cardioMinutes": raw.get("cardioMinutes", 0),
        "peakMinutes": raw.get("peakMinutes", 0),
    }


def to_activity(raw: dict) -> HealthActivity:
    """Build a neutral activity from a Fitbit-shaped dict (test fixtures keep that shape)."""
    azm = _extract_azm(raw)
    start = (
        datetime.fromisoformat(raw["startTime"].replace("Z", "+00:00"))
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )
    return HealthActivity(
        external_id=str(raw.get("logId", "")),
        name=raw.get("activityName", "Unknown"),
        start_time=start,
        duration_ms=raw.get("duration", 0),
        calories=raw.get("calories", 0),
        avg_heart_rate=raw.get("averageHeartRate", 0),
        distance_km=raw.get("distance", 0.0),
        elevation_gain_m=raw.get("elevationGain", 0.0),
        has_gps=bool(raw.get("hasGps", False)),
        zone_minutes=ZoneMinutes(
            fat_burn=azm["fatBurnMinutes"], cardio=azm["cardioMinutes"], peak=azm["peakMinutes"]
        ),
        activity_type_id=raw.get("activityTypeId", 0),
    )


def _convert(value):
    if isinstance(value, dict):
        if "lat" in value:
            return RoutePoint(value["lat"], value["lon"], value.get("ele"))
        return to_activity(value)
    if isinstance(value, list):
        return [_convert(item) for item in value]
    return value


def patch_provider(method: str, *, return_value=_UNSET, side_effect=_UNSET):
    """Patch one ``FakeHealthProvider`` method; dict results become neutral activities."""
    kwargs = {}
    if return_value is not _UNSET:
        kwargs["return_value"] = _convert(return_value)
    if side_effect is not _UNSET:
        kwargs["side_effect"] = (
            _convert(side_effect) if isinstance(side_effect, list) else side_effect
        )
    return patch.object(FakeHealthProvider, method, **kwargs)


def list_activities_with_failures(raw_activities: list):
    """Fake ``list_activities`` that drops unparseable items and reports them like a provider."""

    def _list(*_args, processing_failures=None, **_kwargs):
        activities = []
        for raw in raw_activities:
            try:
                activities.append(to_activity(raw))
            except (KeyError, TypeError, ValueError):
                if processing_failures is not None:
                    processing_failures.append("GOOGLE_HEALTH_ACTIVITY_PROCESSING_FAILED")
        return activities

    return _list
