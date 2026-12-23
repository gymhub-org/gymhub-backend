"""Persist neutral health DTOs into the existing ORM rows."""
from typing import Optional

from .. import models
from .dto import HealthActivity


def store_activity(
    health_data: models.FitbitData,
    activity: HealthActivity,
    provider_name: str,
    log_id: Optional[str],
) -> None:
    """Copy a provider activity into a ``FitbitData`` row (the table name is kept).

    ``fitbit_log_id`` keeps holding the provider's activity id so existing dedup
    queries still work; ``external_id`` and ``provider`` are the neutral columns.
    ``activity_name`` and ``has_gps`` are left to the caller, which resolves them.
    """
    health_data.fitbit_log_id = log_id
    health_data.external_id = log_id
    health_data.provider = provider_name
    health_data.calories = activity.calories
    health_data.heart_rate_avg = activity.avg_heart_rate
    health_data.duration_ms = activity.duration_ms
    health_data.distance_km = activity.distance_km
    health_data.elevation_gain_m = activity.elevation_gain_m
    health_data.azm_fat_burn = activity.zone_minutes.fat_burn
    health_data.azm_cardio = activity.zone_minutes.cardio
    health_data.azm_peak = activity.zone_minutes.peak
