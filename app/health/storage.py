"""Persist neutral health DTOs into the existing ORM rows."""
from typing import Optional

from sqlalchemy.orm import Session

from .. import models
from .dto import HealthActivity


def get_or_create_health_data(db: Session, workout_id: str) -> models.HealthData:
    """The workout's ``HealthData`` row, added to the session (not flushed) when it has none yet."""
    health_data = db.query(models.HealthData).filter(models.HealthData.workout_id == workout_id).first()
    if health_data is None:
        health_data = models.HealthData(workout_id=workout_id)
        db.add(health_data)
    return health_data


def attach_health_data(db: Session, workout: models.Workout) -> models.HealthData:
    """The workout's ``HealthData`` through the relationship (no query when it is loaded), created and linked when absent."""
    if workout.health_data is None:
        health_data = models.HealthData(workout_id=workout.id)
        db.add(health_data)
        workout.health_data = health_data
    return workout.health_data


def store_activity(
    health_data: models.HealthData,
    activity: HealthActivity,
    provider_name: str,
    log_id: Optional[str],
) -> None:
    """Copy a provider activity into a ``HealthData`` row (the table name is kept).

    ``provider_log_id`` (column ``fitbit_log_id``) keeps holding the provider's activity id so existing dedup
    queries still work; ``external_id`` and ``provider`` are the neutral columns.
    ``activity_name`` and ``has_gps`` are left to the caller, which resolves them.
    """
    health_data.provider_log_id = log_id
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
