"""Persist neutral health DTOs into the existing ORM rows."""
from typing import Optional

from .. import models
from .dto import HealthActivity


def store_activity(
    fitbit_data: models.FitbitData,
    activity: HealthActivity,
    provider_name: str,
    log_id: Optional[str],
) -> None:
    """Copy a provider activity into a ``FitbitData`` row (the table name is kept).

    ``fitbit_log_id`` keeps holding the provider's activity id so existing dedup
    queries still work; ``external_id`` and ``provider`` are the neutral columns.
    ``activity_name`` and ``has_gps`` are left to the caller, which resolves them.
    """
    fitbit_data.fitbit_log_id = log_id
    fitbit_data.external_id = log_id
    fitbit_data.provider = provider_name
    fitbit_data.calories = activity.calories
    fitbit_data.heart_rate_avg = activity.avg_heart_rate
    fitbit_data.duration_ms = activity.duration_ms
    fitbit_data.distance_km = activity.distance_km
    fitbit_data.elevation_gain_m = activity.elevation_gain_m
    fitbit_data.azm_fat_burn = activity.zone_minutes.fat_burn
    fitbit_data.azm_cardio = activity.zone_minutes.cardio
    fitbit_data.azm_peak = activity.zone_minutes.peak
