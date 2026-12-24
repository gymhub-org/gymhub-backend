"""The bulk health sync use case, called directly with a stub provider (the route tests cover HTTP)."""
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from app import models, schemas
from app.health import HealthActivity, HealthProcessingError, HealthProviderError, HealthRateLimitedError
from app.health_sync import BulkSyncFailure, run_bulk_sync


@pytest.fixture
def user(db):
    u = models.User(email="bulk@test.com", name="Bulk")
    db.add(u)
    db.flush()
    return u


def tokens(db, user, calendar=True):
    t = models.UserTokens(user_id=user.id, selected_calendar_id="cal" if calendar else None)
    db.add(t)
    db.commit()
    return t


def workout(db, user, *, hours_ago=3, log_id=None, name=None, calories=0, event="ev"):
    start = datetime.utcnow() - timedelta(hours=hours_ago)
    w = models.Workout(user_id=user.id, title="Gym", start_time=start, end_time=start + timedelta(hours=1), google_event_id=event)
    db.add(w)
    db.flush()
    if name or log_id:
        db.add(models.FitbitData(workout_id=w.id, fitbit_log_id=log_id, activity_name=name or "Run", calories=calories))
    db.commit()
    return w


def activity(log_id="L1", name="Weights", calories=250):
    return HealthActivity(external_id=log_id, name=name, start_time=datetime.utcnow(), duration_ms=3600000, calories=calories)


def provider(find=None):
    p = MagicMock()
    p.name = "google_health"
    p.reports_gps_in_listing = True
    p.list_activities.return_value = []
    p.find_activity.side_effect = find if callable(find) else None
    if not callable(find):
        p.find_activity.return_value = find
    return p


def run(db, user, prov, push=None, cutoff_days=7):
    t = db.query(models.UserTokens).filter_by(user_id=user.id).first()
    push = push or MagicMock()
    result = run_bulk_sync(db, user.id, t, prov, datetime.utcnow() - timedelta(days=cutoff_days), "corr", push)
    return result, push


def test_a_matched_workout_is_stored_and_pushed_to_the_calendar(db, user):
    tokens(db, user)
    w = workout(db, user)
    result, push = run(db, user, provider(activity()))
    db.refresh(w)
    assert (result.synced, result.outcome) == (1, schemas.SyncOutcome.SUCCESS)
    assert w.fitbit_data.fitbit_log_id == "L1" and w.fitbit_data.activity_name == "Weights" and w.fitbit_data.calories == 250
    assert push.call_count == 1 and "1 emparejado(s)" in result.message and "1 actualizado(s) en Calendar" in result.message


def test_no_activity_found_counts_not_found_and_resets_a_stale_walk(db, user):
    tokens(db, user)
    w = workout(db, user, name="Walk")
    result, _ = run(db, user, provider(None))
    db.refresh(w)
    assert (result.synced, result.not_found, result.outcome) == (0, 1, schemas.SyncOutcome.NO_DATA)
    assert w.fitbit_data.activity_name == "Unknown"


def test_an_activity_already_stored_on_another_workout_is_not_matched_twice(db, user):
    tokens(db, user)
    workout(db, user, hours_ago=30, log_id="L1", name="Weights", calories=300, event="old")
    workout(db, user, hours_ago=3)
    result, _ = run(db, user, provider(activity("L1")))
    assert (result.synced, result.not_found) == (0, 1)


def test_a_rate_limit_stops_the_run_and_reports_a_retryable_issue(db, user):
    tokens(db, user)
    workout(db, user, hours_ago=3, event="a")
    workout(db, user, hours_ago=5, event="b")
    err = HealthRateLimitedError("health_api", "GOOGLE_HEALTH_RATE_LIMITED", 429, True)
    result, _ = run(db, user, provider(find=lambda *a, **k: (_ for _ in ()).throw(err)))
    assert result.outcome == schemas.SyncOutcome.PARTIAL
    assert [(i.code, i.retryable) for i in result.issues] == [("GOOGLE_HEALTH_RATE_LIMITED", True)]
    assert "2 pendientes (rate limit)" in result.message


def test_a_processing_error_counts_as_failed_without_stopping(db, user):
    tokens(db, user)
    workout(db, user)
    err = HealthProcessingError("processing", "X", 500, False)
    result, _ = run(db, user, provider(find=lambda *a, **k: (_ for _ in ()).throw(err)))
    assert (result.failed, result.outcome) == (1, schemas.SyncOutcome.PARTIAL)
    assert result.issues[0].code == "GOOGLE_HEALTH_ACTIVITY_PROCESSING_FAILED" and result.issues[0].count == 1


def test_a_fatal_provider_error_is_reported_as_an_issue(db, user):
    tokens(db, user)
    workout(db, user)
    err = HealthProviderError("health_api", "GOOGLE_HEALTH_UNAVAILABLE", 503, True)
    result, _ = run(db, user, provider(find=lambda *a, **k: (_ for _ in ()).throw(err)))
    assert result.outcome == schemas.SyncOutcome.PARTIAL
    assert [(i.code, i.retryable) for i in result.issues] == [("GOOGLE_HEALTH_UNAVAILABLE", True)]


def test_an_unexpected_matching_error_rolls_back_and_raises(db, user):
    tokens(db, user)
    workout(db, user)
    with pytest.raises(BulkSyncFailure) as err:
        run(db, user, provider(find=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))))
    assert (err.value.code, err.value.exception_type) == ("HEALTH_MATCHING_FAILED", "RuntimeError")


def test_the_retroactive_fix_runs_once_for_weights_matched_in_earlier_runs(db, user):
    tokens(db, user)
    w = workout(db, user, hours_ago=40, log_id="OLD", name="Weights", calories=300, event="old")
    _, push = run(db, user, provider(None))
    db.refresh(w)
    assert push.call_count == 1 and w.fitbit_data.calendar_fix_applied is True
    _, push2 = run(db, user, provider(None))
    assert push2.call_count == 0


def test_no_calendar_calls_without_a_selected_calendar(db, user):
    tokens(db, user, calendar=False)
    workout(db, user)
    result, push = run(db, user, provider(activity()))
    assert result.synced == 1 and push.call_count == 0 and "Calendar" not in result.message


def test_a_stale_walk_with_no_calories_is_rematched_to_the_right_activity(db, user):
    tokens(db, user)
    w = workout(db, user, hours_ago=40, log_id="WALK", name="Walk", calories=0, event="old")
    result, push = run(db, user, provider(activity("RIGHT", "Weights", 280)))
    db.refresh(w)
    assert w.fitbit_data.fitbit_log_id == "RIGHT" and w.fitbit_data.activity_name == "Weights" and w.fitbit_data.calories == 280
    assert "1 re-matcher(s) (nuevos datos)" in result.message and push.call_count >= 1


def test_a_rematch_to_the_same_activity_changes_nothing(db, user):
    tokens(db, user)
    w = workout(db, user, hours_ago=40, log_id="SAME", name="Walk", calories=0, event="old")
    result, _ = run(db, user, provider(activity("SAME", "Weights", 280)))
    db.refresh(w)
    assert w.fitbit_data.activity_name == "Walk" and "re-matcher" not in result.message


# --- create missing + shared diagnostics --------------------------------------------------------

import uuid  # noqa: E402

from app.health_sync import CreateMissingFailure, create_missing_workouts  # noqa: E402
from app.sync_diagnostics import canonical_correlation_id  # noqa: E402


def test_the_correlation_id_is_kept_only_when_it_is_a_canonical_uuid4():
    good = str(uuid.uuid4())
    assert canonical_correlation_id(good) == good
    for bad in (None, "", "abc", str(uuid.uuid1()), good.upper()):
        replaced = canonical_correlation_id(bad)
        assert replaced != bad and uuid.UUID(replaced).version == 4


def test_create_missing_creates_workout_health_data_and_cardio_set(db, user):
    muscle = models.Muscle(name="cardio", kind="cardio")
    db.add(muscle)
    db.flush()
    db.add(models.Exercise(name="cardio", muscle_id=muscle.id, tracking_type="cardio"))
    db.commit()
    run_ = HealthActivity("R1", "Run", datetime(2026, 6, 1, 8, 0), duration_ms=1800000, calories=300, distance_km=5.0)
    created = create_missing_workouts(db, user.id, provider(None), [run_])
    w = db.query(models.Workout).filter_by(user_id=user.id).one()
    assert created == [{"activity_name": "Run", "date": "2026-06-01 08:00"}]
    assert w.title == "Run" and w.end_time == datetime(2026, 6, 1, 8, 30)
    assert w.fitbit_data.fitbit_log_id == "R1" and w.fitbit_data.provider == "google_health"
    assert db.query(models.ExerciseSet).filter_by(workout_id=w.id).count() == 1


def test_a_failing_gps_probe_only_clears_the_gps_flag(db, user):
    prov = provider(None)
    prov.reports_gps_in_listing = False
    prov.has_gps.side_effect = HealthProviderError("health_api", "GOOGLE_HEALTH_UNAVAILABLE", 503, True)
    create_missing_workouts(db, user.id, prov, [HealthActivity("R2", "Run", datetime(2026, 6, 2, 8, 0), duration_ms=60000)])
    assert db.query(models.Workout).one().fitbit_data.has_gps is False


def test_a_save_failure_rolls_back_and_raises(db, user):
    db.commit()
    bad = HealthActivity("R3", "Run", datetime(2026, 6, 3, 8, 0), duration_ms=60000)
    with patch_flush(db):
        with pytest.raises(CreateMissingFailure) as err:
            create_missing_workouts(db, user.id, provider(None), [bad])
    assert err.value.exception_type == "RuntimeError"
    assert db.query(models.Workout).count() == 0


def patch_flush(db):
    from unittest.mock import patch

    return patch.object(db, "flush", side_effect=RuntimeError("boom"))
