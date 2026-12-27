"""The Calendar import use case, called directly (the route tests cover it end to end)."""
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from googleapiclient.errors import HttpError

from app import calendar_import, models
from app.calendar_import import CalendarFetchError, fetch_events, prune_missing
from app.calendar_import.fetch import provider_diagnostic
from app.calendar_import.health import apply_parsed_health
from app.calendar_import.sets import resolve_set_rows


@pytest.fixture
def world(db):
    user = models.User(email="cal@test.com", name="Cal")
    pecho = models.Muscle(name="pecho")
    db.add_all([user, pecho])
    db.flush()
    bench = models.Exercise(name="press banca", muscle_id=pecho.id)
    db.add(bench)
    db.commit()
    return type("World", (), {"user": user, "pecho": pecho, "bench": bench, "muscles": {"pecho": pecho}})


def event(desc, status="confirmed", event_id="ev1"):
    return {
        "id": event_id,
        "status": status,
        "summary": "Pecho",
        "description": desc,
        "start": {"dateTime": "2026-12-01T10:00:00Z"},
        "end": {"dateTime": "2026-12-01T11:00:00Z"},
    }


def run(db, world, ev, fixes=None):
    outcome = calendar_import.import_event(
        db, world.user.id, ev, muscle_map=world.muscles, locale="es",
        correct_description=(fixes.append if fixes is not None else (lambda w: None)),
    )
    db.flush()  # the session does not autoflush
    return outcome


def test_an_event_without_a_gymhub_tag_or_workout_format_is_ignored(db, world):
    outcome = run(db, world, event("just a meeting"))
    assert outcome == calendar_import.EventOutcome(False, False)
    assert db.query(models.Workout).count() == 0


def test_a_tagged_event_creates_a_workout_with_its_sets(db, world):
    outcome = run(db, world, event("[GymHub]\nPecho - Press banca 80kg"))
    assert outcome.processed is True
    workout = db.query(models.Workout).one()
    assert workout.google_event_id == "ev1" and workout.start_time == datetime(2026, 12, 1, 10, 0)
    assert db.query(models.ExerciseSet).filter_by(workout_id=workout.id).count() >= 1


def test_a_cancelled_event_deletes_its_workout(db, world):
    run(db, world, event("[GymHub]\nPecho - Press banca 80kg"))
    db.commit()
    run(db, world, event("", status="cancelled"))
    db.commit()
    assert db.query(models.Workout).count() == 0


def test_a_second_import_that_understands_nothing_keeps_the_stored_sets(db, world):
    run(db, world, event("[GymHub]\nPecho - Press banca 80kg"))
    db.commit()
    before = db.query(models.ExerciseSet).count()
    outcome = run(db, world, event("[GymHub]\n"))
    assert outcome.kept_unchanged is False  # nothing was skipped: there was simply nothing to read
    assert db.query(models.ExerciseSet).count() == before


def test_a_line_whose_muscle_is_unknown_is_skipped_and_counted(db, world):
    parsed = [{"exercise_name": "x", "muscle_name": "nada", "value": "5", "measurement": "reps"}]
    result = resolve_set_rows(db, parsed, "es", world.muscles)
    assert result.rows == [] and len(result.skipped) == 1


def test_a_non_numeric_value_is_skipped_not_raised(db, world):
    parsed = [{"exercise_name": "press banca", "muscle_name": "pecho", "value": "abc", "measurement": "kg"}]
    result = resolve_set_rows(db, parsed, "es", world.muscles)
    assert result.rows == [] and len(result.skipped) == 1


def test_a_stale_walk_on_a_weights_workout_is_dropped_and_reported(db, world):
    workout = models.Workout(user_id=world.user.id, start_time=datetime(2026, 12, 1), end_time=datetime(2026, 12, 1, 1), title="t")
    db.add(workout)
    db.flush()
    stale = apply_parsed_health(db, workout, {"activity_name": "Walk", "calories": 50}, has_weight_sets=True)
    db.flush()
    assert stale is True
    db.refresh(workout)
    assert workout.health_data.activity_name == "Unknown" and workout.health_data.calories == 50


def test_health_without_weight_sets_keeps_the_parsed_activity(db, world):
    workout = models.Workout(user_id=world.user.id, start_time=datetime(2026, 12, 1), end_time=datetime(2026, 12, 1, 1), title="t")
    db.add(workout)
    db.flush()
    assert apply_parsed_health(db, workout, {"activity_name": "Run"}, has_weight_sets=False) is False
    db.flush()
    db.refresh(workout)
    assert workout.health_data.activity_name == "Run"


# --- fetch and prune -----------------------------------------------------------------------------

def http_error(status):
    return HttpError(MagicMock(status=status), b"{}")


def test_the_provider_status_maps_to_a_diagnostic_code():
    assert provider_diagnostic(401) == ("GOOGLE_CALENDAR_REAUTH_REQUIRED", False)
    assert provider_diagnostic(429) == ("GOOGLE_CALENDAR_API_RATE_LIMITED", True)
    assert provider_diagnostic(504) == ("GOOGLE_CALENDAR_API_TIMEOUT", True)
    assert provider_diagnostic(404) == ("GOOGLE_CALENDAR_API_REJECTED", False)
    assert provider_diagnostic(500) == ("GOOGLE_CALENDAR_API_UNAVAILABLE", True)
    assert provider_diagnostic(None) == ("GOOGLE_CALENDAR_API_UNAVAILABLE", True)


def test_a_full_read_pages_through_the_window_and_keeps_the_last_sync_token():
    service = MagicMock()
    service.events().list().execute.side_effect = [
        {"items": [{"id": "a"}], "nextPageToken": "p2"},
        {"items": [{"id": "b"}], "nextSyncToken": "tok"},
    ]
    fetched = fetch_events(service, "primary", None)
    assert [e["id"] for e in fetched.events] == ["a", "b"]
    assert fetched.next_sync_token == "tok" and fetched.is_incremental is False and fetched.window_start is not None


def test_an_incremental_read_uses_the_token_and_has_no_window():
    service = MagicMock()
    service.events().list().execute.return_value = {"items": [{"id": "a"}], "nextSyncToken": "new"}
    fetched = fetch_events(service, "primary", "old")
    assert fetched.is_incremental is True and fetched.window_start is None and fetched.next_sync_token == "new"


def test_an_expired_token_falls_back_to_a_full_read():
    service = MagicMock()
    service.events().list().execute.side_effect = [http_error(410), {"items": [{"id": "z"}], "nextSyncToken": "t"}]
    fetched = fetch_events(service, "primary", "stale")
    assert fetched.sync_token_expired is True and fetched.is_incremental is False
    assert [e["id"] for e in fetched.events] == ["z"] and fetched.window_start is not None


def test_a_provider_failure_raises_a_fetch_error_with_its_diagnostic():
    service = MagicMock()
    service.events().list().execute.side_effect = http_error(429)
    with pytest.raises(CalendarFetchError) as err:
        fetch_events(service, "primary", None)
    assert (err.value.code, err.value.retryable, err.value.provider_status) == ("GOOGLE_CALENDAR_API_RATE_LIMITED", True, 429)


def test_only_workouts_google_confirms_gone_are_pruned(db, world):
    window = datetime(2026, 1, 1)
    keep, gone, alive, unseen_unknown = (
        models.Workout(user_id=world.user.id, google_event_id=eid, start_time=datetime(2026, 6, 1), end_time=datetime(2026, 6, 1, 1), title="t")
        for eid in ("listed", "gone", "alive", "unknown")
    )
    db.add_all([keep, gone, alive, unseen_unknown])
    db.commit()
    service = MagicMock()
    def get(calendarId, eventId):  # noqa: N803
        call = MagicMock()
        if eventId == "gone":
            call.execute.side_effect = http_error(404)
        elif eventId == "alive":
            call.execute.return_value = {"status": "confirmed"}
        else:
            call.execute.side_effect = RuntimeError("timeout")
        return call
    service.events().get.side_effect = get
    deleted = prune_missing(db, service, "primary", world.user.id, window, {"listed"})
    db.commit()
    assert deleted == 1
    assert {w.google_event_id for w in db.query(models.Workout)} == {"listed", "alive", "unknown"}
