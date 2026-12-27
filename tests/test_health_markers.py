"""Calendar descriptions write the ``[Health]`` block and still read the legacy ``[Fitbit]`` ones."""
from datetime import datetime

import pytest

from app import calendar_utils, models
from app.services.google_calendar import build_workout_description


@pytest.mark.parametrize("marker", ["[Health]", "[Fitbit]", "[Fitbit Metrics]"])
def test_reads_current_and_legacy_health_blocks(db, marker):
    description = f"[GymHub]\n\n{marker}\nCalorias: 250 kcal\nDuracion: 40 min\nActividad: Running\n"

    parsed = calendar_utils.parse_calendar_description(description, db)

    assert parsed["sets"] == []
    assert parsed["health"] == {"calories": 250, "duration_ms": 2_400_000, "activity_name": "Running"}


def test_writes_the_health_block(db):
    user = models.User(email="run@test.com", calendar_health_metrics=True)
    db.add(user)
    db.commit()
    workout = models.Workout(user_id=user.id, title="Run", start_time=datetime(2026, 1, 1, 10), end_time=datetime(2026, 1, 1, 11))
    health = models.HealthData(
        provider_log_id="log-1", calories=250, heart_rate_avg=130, duration_ms=2_400_000,
        activity_name="Running", azm_fat_burn=0, azm_cardio=0, azm_peak=0,
    )

    description = build_workout_description(db, workout, health)

    assert "\n[Health]\n" in description
    assert "[Fitbit]" not in description
    assert "Actividad: Running" in description
