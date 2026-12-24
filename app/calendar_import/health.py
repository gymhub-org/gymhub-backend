"""Store the health block parsed from a Calendar description on its workout."""
from sqlalchemy.orm import Session

from .. import models


def apply_parsed_health(db: Session, workout: models.Workout, parsed: dict, has_weight_sets: bool) -> bool:
    """Create or update the workout's ``FitbitData`` row from ``parsed``.

    Returns True when a stale ``Walk`` activity name was met on a weights workout: that value is
    not restored (the bulk health sync decides the real activity) and the caller may push a fix.
    """
    stale_walk_detected = False
    # If the calendar description was populated by a previous sync with a
    # stale activity_name (e.g. "Walk" from the original bug), don't blindly
    # restore it for weights workouts — the bulk sync will determine it.
    if has_weight_sets:
        parsed_activity = (parsed.get("activity_name") or "").lower()
        if parsed_activity == "walk":
            stale_walk_detected = True
            parsed.pop("activity_name", None)

    existing_fd = workout.fitbit_data
    if existing_fd:
        existing_fd.calories = parsed.get("calories", existing_fd.calories)
        existing_fd.heart_rate_avg = parsed.get("heart_rate_avg", existing_fd.heart_rate_avg)
        existing_fd.duration_ms = parsed.get("duration_ms", existing_fd.duration_ms)
        existing_fd.distance_km = parsed.get("distance_km", existing_fd.distance_km)
        existing_fd.elevation_gain_m = parsed.get("elevation_gain_m", existing_fd.elevation_gain_m)
        # For weights workouts, reset a stale "Walk" so it's not preserved
        if has_weight_sets and existing_fd.activity_name and existing_fd.activity_name.lower() == "walk":
            existing_fd.activity_name = "Unknown"
        else:
            existing_fd.activity_name = parsed.get("activity_name", existing_fd.activity_name)
        existing_fd.azm_fat_burn = parsed.get("azm_fat_burn", existing_fd.azm_fat_burn)
        existing_fd.azm_cardio = parsed.get("azm_cardio", existing_fd.azm_cardio)
        existing_fd.azm_peak = parsed.get("azm_peak", existing_fd.azm_peak)
    else:
        new_activity_name = parsed.get("activity_name", "Unknown")
        if has_weight_sets and new_activity_name.lower() == "walk":
            new_activity_name = "Unknown"
        db.add(
            models.FitbitData(
                workout_id=workout.id,
                calories=parsed.get("calories", 0),
                heart_rate_avg=parsed.get("heart_rate_avg", 0),
                duration_ms=parsed.get("duration_ms", 0),
                distance_km=parsed.get("distance_km", 0.0),
                elevation_gain_m=parsed.get("elevation_gain_m", 0.0),
                activity_name=new_activity_name,
                azm_fat_burn=parsed.get("azm_fat_burn", 0),
                azm_cardio=parsed.get("azm_cardio", 0),
                azm_peak=parsed.get("azm_peak", 0),
            )
        )
    return stale_walk_detected
