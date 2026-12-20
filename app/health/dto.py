"""Neutral data transfer objects returned by health providers.

Routers must only consume these types so they never depend on a provider's
response shape. All DTOs are immutable. Units are normalised: durations in
milliseconds, distances in kilometres, timestamps as naive UTC datetimes
unless noted otherwise.
"""
from dataclasses import dataclass, field, fields
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class ZoneMinutes:
    """Active Zone Minutes split by heart-rate zone."""

    fat_burn: int = 0
    cardio: int = 0
    peak: int = 0


@dataclass(frozen=True)
class RoutePoint:
    """One GPS trackpoint of a workout route."""

    lat: float
    lon: float
    ele: Optional[float] = None


@dataclass(frozen=True)
class HealthTokens:
    """OAuth credentials returned by a code exchange."""

    access_token: str
    refresh_token: str
    provider_user_id: Optional[str] = None
    expires_in: Optional[int] = None
    scopes: Optional[str] = None
    legacy_user_id: Optional[str] = None


@dataclass(frozen=True)
class HealthActivity:
    """A workout recorded by the wearable/provider."""

    external_id: str
    name: str
    start_time: datetime
    duration_ms: int = 0
    calories: int = 0
    avg_heart_rate: int = 0
    distance_km: float = 0.0
    elevation_gain_m: float = 0.0
    has_gps: bool = False
    zone_minutes: ZoneMinutes = field(default_factory=ZoneMinutes)
    activity_type_id: int = 0


@dataclass(frozen=True)
class SleepSession:
    """One sleep log (main sleep or nap)."""

    external_id: str
    date: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    duration_ms: int = 0
    efficiency: int = 0
    minutes_asleep: int = 0
    minutes_awake: int = 0
    minutes_to_fall_asleep: int = 0
    time_in_bed: int = 0
    minutes_deep: int = 0
    minutes_light: int = 0
    minutes_rem: int = 0
    minutes_wake: int = 0
    is_main_sleep: bool = True
    log_type: Optional[str] = None


@dataclass(frozen=True)
class DailyMetrics:
    """Daily aggregates. ``None`` means the provider did not report the field."""

    date: str
    steps: Optional[int] = None
    floors: Optional[int] = None
    calories_out: Optional[int] = None
    distance_km: Optional[float] = None
    minutes_sedentary: Optional[int] = None
    minutes_lightly_active: Optional[int] = None
    minutes_fairly_active: Optional[int] = None
    minutes_very_active: Optional[int] = None
    resting_heart_rate: Optional[int] = None

    def values(self) -> dict:
        """Return only the metrics the provider reported, keyed by field name."""
        return {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if f.name != "date" and getattr(self, f.name) is not None
        }
