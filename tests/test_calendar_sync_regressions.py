"""Regression tests for destructive Google Calendar sync behavior (audit C1, C3).

Each test asserts an explicit oracle: the database state read back after the sync,
not just the HTTP status of the response.
"""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from googleapiclient.errors import HttpError as GHttpError

from app import models
from app.catalog.models import ExerciseName


def _user(db):
    return db.query(models.User).filter(models.User.email == "user@test.com").first()


def _connect_calendar(db, user_id, *, sync_token=None):
    tokens = models.UserTokens(
        user_id=user_id,
        google_access_token="fake-access",
        google_refresh_token="fake-refresh",
        selected_calendar_id="cal-123",
        google_calendar_sync_token=sync_token,
    )
    db.add(tokens)
    db.commit()
    return tokens


def _synced_workout(db, user_id, event_id, day=1):
    workout = models.Workout(
        user_id=user_id,
        google_event_id=event_id,
        title=f"Workout {event_id}",
        start_time=datetime(2026, 6, day, 10, 0),
        end_time=datetime(2026, 6, day, 11, 0),
    )
    db.add(workout)
    db.commit()
    return workout


def _http_error(status):
    resp = MagicMock()
    resp.status = status
    return GHttpError(resp=resp, content=b"")


def _event_exists_in_google():
    """`events().get()` answer for an event that is still alive in Google."""
    return {"id": "any", "status": "confirmed"}


def _service(*, list_results, get_result=None, get_error=None):
    """Mock Calendar service: `list` yields `list_results` in order, `get` answers per call."""
    svc = MagicMock()
    svc.events.return_value.list.return_value.execute.side_effect = list_results
    get_exec = svc.events.return_value.get.return_value.execute
    if get_error is not None:
        get_exec.side_effect = get_error
    else:
        get_exec.return_value = get_result or _event_exists_in_google()
    return svc


async def _sync(client, headers, svc):
    with (
        patch("app.calendar_sync.service.get_google_credentials", return_value=MagicMock()),
        patch("app.calendar_sync.service.build", return_value=svc),
    ):
        return await client.post("/workouts/sync-all", headers=headers)


def _event_ids(db, user_id):
    db.expire_all()
    rows = (
        db.query(models.Workout.google_event_id)
        .filter(models.Workout.user_id == user_id)
        .all()
    )
    return sorted(r[0] for r in rows)


# ---------------------------------------------------------------------------
# C1: full sync must only delete workouts whose event is confirmed gone
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_full_sync_empty_listing_keeps_workouts_when_events_still_exist(
    client, auth_headers, db
):
    """Google answering `items: []` (wrong calendar, hiccup) must not wipe local workouts."""
    user = _user(db)
    _connect_calendar(db, user.id)
    for i in range(3):
        _synced_workout(db, user.id, f"evt-{i}", day=i + 1)
    svc = _service(list_results=[{"items": [], "nextSyncToken": "tok"}])

    resp = await _sync(client, auth_headers, svc)

    assert resp.status_code == 200
    assert _event_ids(db, user.id) == ["evt-0", "evt-1", "evt-2"]


@pytest.mark.anyio
async def test_full_sync_partial_listing_keeps_workouts_missing_from_the_page_set(
    client, auth_headers, db
):
    """An event absent from the listing but still alive on Google is not an orphan."""
    user = _user(db)
    _connect_calendar(db, user.id)
    _synced_workout(db, user.id, "listed", day=1)
    _synced_workout(db, user.id, "unlisted", day=2)
    listed = {
        "id": "listed",
        "summary": "Workout listed",
        "description": "[GymHub]\n",
        "start": {"dateTime": "2026-06-01T10:00:00Z"},
        "end": {"dateTime": "2026-06-01T11:00:00Z"},
    }
    svc = _service(list_results=[{"items": [listed], "nextSyncToken": "tok"}])

    resp = await _sync(client, auth_headers, svc)

    assert resp.status_code == 200
    assert _event_ids(db, user.id) == ["listed", "unlisted"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "get_kwargs",
    [
        pytest.param({"get_error": _http_error(404)}, id="get-404"),
        pytest.param({"get_error": _http_error(410)}, id="get-410-gone"),
        pytest.param({"get_result": {"id": "x", "status": "cancelled"}}, id="get-cancelled"),
    ],
)
async def test_full_sync_deletes_workout_whose_event_is_confirmed_gone(
    client, auth_headers, db, get_kwargs
):
    user = _user(db)
    _connect_calendar(db, user.id)
    _synced_workout(db, user.id, "gone-evt")
    svc = _service(list_results=[{"items": [], "nextSyncToken": "tok"}], **get_kwargs)

    resp = await _sync(client, auth_headers, svc)

    assert resp.status_code == 200
    assert "deleted 1 orphaned" in resp.json()["message"]
    assert _event_ids(db, user.id) == []


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
async def test_full_sync_keeps_workout_when_confirmation_lookup_fails(
    client, auth_headers, db, status
):
    """Quota, auth or server errors on the confirmation call prove nothing: keep the data."""
    user = _user(db)
    _connect_calendar(db, user.id)
    _synced_workout(db, user.id, "unknown-evt")
    svc = _service(
        list_results=[{"items": [], "nextSyncToken": "tok"}],
        get_error=_http_error(status),
    )

    resp = await _sync(client, auth_headers, svc)

    assert resp.status_code == 200
    assert _event_ids(db, user.id) == ["unknown-evt"]


@pytest.mark.anyio
async def test_full_sync_keeps_workout_when_confirmation_lookup_raises_unexpectedly(
    client, auth_headers, db
):
    user = _user(db)
    _connect_calendar(db, user.id)
    _synced_workout(db, user.id, "unknown-evt")
    svc = _service(
        list_results=[{"items": [], "nextSyncToken": "tok"}],
        get_error=TimeoutError("socket timeout"),
    )

    resp = await _sync(client, auth_headers, svc)

    assert resp.status_code == 200
    assert _event_ids(db, user.id) == ["unknown-evt"]


@pytest.mark.anyio
async def test_full_sync_page_failure_after_first_page_deletes_nothing(
    client, auth_headers, db
):
    """Page 2 failing is a 5xx with no deletions and no sync token stored."""
    user = _user(db)
    tokens = _connect_calendar(db, user.id)
    _synced_workout(db, user.id, "keep-me")
    page1 = {"items": [], "nextPageToken": "p2"}
    svc = _service(
        list_results=[page1, _http_error(500)],
        get_error=_http_error(404),  # even if asked, the event would look gone
    )

    resp = await _sync(client, auth_headers, svc)

    assert resp.status_code == 500
    assert _event_ids(db, user.id) == ["keep-me"]
    db.refresh(tokens)
    assert tokens.google_calendar_sync_token is None


@pytest.mark.anyio
async def test_full_sync_does_not_delete_other_users_workouts(client, auth_headers, db):
    user = _user(db)
    _connect_calendar(db, user.id)
    other = models.User(email="other@test.com", name="Other")
    db.add(other)
    db.commit()
    _synced_workout(db, other.id, "other-evt")
    svc = _service(
        list_results=[{"items": [], "nextSyncToken": "tok"}],
        get_error=_http_error(404),
    )

    resp = await _sync(client, auth_headers, svc)

    assert resp.status_code == 200
    assert _event_ids(db, other.id) == ["other-evt"]


# ---------------------------------------------------------------------------
# C3: re-sync of an existing workout must not silently drop sets
# ---------------------------------------------------------------------------


def _catalog(db):
    chest = models.Muscle(name="pecho")
    db.add(chest)
    db.flush()
    bench = models.Exercise(name="press banca", muscle_id=chest.id)
    fly = models.Exercise(name="aperturas", muscle_id=chest.id)
    db.add_all([bench, fly])
    db.commit()
    return bench, fly


def _workout_with_sets(db, user_id, event_id, exercises):
    workout = _synced_workout(db, user_id, event_id)
    for exercise, value in exercises:
        db.add(
            models.ExerciseSet(
                workout_id=workout.id,
                exercise_id=exercise.id,
                value=value,
                measurement="kg",
            )
        )
    db.commit()
    return workout


def _event(event_id, description):
    return {
        "id": event_id,
        "summary": "Chest day",
        "description": description,
        "status": "confirmed",
        "start": {"dateTime": "2026-06-01T10:00:00Z"},
        "end": {"dateTime": "2026-06-01T11:00:00Z"},
    }


def _sets_of(db, workout_id):
    db.expire_all()
    rows = (
        db.query(models.Exercise.name, models.ExerciseSet.value)
        .join(models.ExerciseSet, models.ExerciseSet.exercise_id == models.Exercise.id)
        .filter(models.ExerciseSet.workout_id == workout_id)
        .all()
    )
    return sorted((name, value) for name, value in rows)


async def _resync(client, headers, event):
    svc = _service(list_results=[{"items": [event], "nextSyncToken": "tok"}])
    return await _sync(client, headers, svc)


@pytest.mark.anyio
async def test_resync_with_unknown_exercise_lines_attaches_them_to_pending_exercises(
    client, auth_headers, db
):
    """An unknown exercise name is never lost: its sets go to a pending exercise (catalog 3a)."""
    user = _user(db)
    _connect_calendar(db, user.id)
    bench, fly = _catalog(db)
    workout = _workout_with_sets(db, user.id, "evt-1", [(bench, "80"), (fly, "20")])
    description = "[GymHub]\nPecho - Press banca 80kg\nPecho - Aperturass 20kg\nPecho - Cruces 15kg"

    resp = await _resync(client, auth_headers, _event("evt-1", description))

    assert resp.status_code == 200
    assert _sets_of(db, workout.id) == [("aperturass", "20"), ("cruces", "15"), ("press banca", "80")]
    pending = db.query(models.Exercise).filter(models.Exercise.status == "pending").all()
    assert sorted(e.name for e in pending) == ["aperturass", "cruces"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "description",
    [
        pytest.param("", id="empty"),
        pytest.param("[GymHub]\n", id="tag-only"),
        pytest.param("[GymHub]\nrandom notes without structure", id="garbled"),
        pytest.param("[GymHub]\nSwim - Crawl 30min", id="unrecognised-muscle"),
    ],
)
async def test_resync_with_empty_or_garbled_description_keeps_existing_sets(
    client, auth_headers, db, description
):
    user = _user(db)
    _connect_calendar(db, user.id)
    bench, fly = _catalog(db)
    workout = _workout_with_sets(db, user.id, "evt-1", [(bench, "80"), (fly, "20")])

    resp = await _resync(client, auth_headers, _event("evt-1", description))

    assert resp.status_code == 200
    assert _sets_of(db, workout.id) == [("aperturas", "20"), ("press banca", "80")]


@pytest.mark.anyio
async def test_resync_with_fully_recognised_description_replaces_sets(
    client, auth_headers, db
):
    """The edit path still works: a clean description is the new source of truth."""
    user = _user(db)
    _connect_calendar(db, user.id)
    bench, fly = _catalog(db)
    workout = _workout_with_sets(db, user.id, "evt-1", [(bench, "80"), (fly, "20")])
    description = "[GymHub]\nPecho - Press banca 90kg"

    resp = await _resync(client, auth_headers, _event("evt-1", description))

    assert resp.status_code == 200
    assert _sets_of(db, workout.id) == [("press banca", "90")]


@pytest.mark.anyio
async def test_resync_reports_workouts_kept_unchanged_because_of_unrecognised_lines(
    client, auth_headers, db
):
    user = _user(db)
    _connect_calendar(db, user.id)
    bench, _ = _catalog(db)
    _workout_with_sets(db, user.id, "evt-1", [(bench, "80")])
    # an exercise name that matches two exercises of the muscle cannot be placed: the line is
    # skipped and the stored sets are kept
    pecho = db.query(models.Muscle).filter(models.Muscle.name == "pecho").one()
    for n in (1, 2):
        twin = models.Exercise(name=f"cruces {n}", muscle_id=pecho.id)
        db.add(twin)
        db.flush()
        db.add(ExerciseName(exercise_id=twin.id, locale="es", name="Cruces", normalized="cruces", kind="alias"))
    db.commit()
    description = "[GymHub]\nPecho - Press banca 80kg\nPecho - Cruces 15kg"

    resp = await _resync(client, auth_headers, _event("evt-1", description))

    assert "1 kept unchanged" in resp.json()["message"]


@pytest.mark.anyio
async def test_sync_is_idempotent_for_the_same_event(client, auth_headers, db):
    user = _user(db)
    _connect_calendar(db, user.id)
    _catalog(db)
    description = "[GymHub]\nPecho - Press banca 80kg\nPecho - Aperturas 20kg\n[Fitbit]\nCalorías: 300"
    event = _event("evt-1", description)

    for _ in range(2):
        resp = await _resync(client, auth_headers, event)
        assert resp.status_code == 200

    workout = (
        db.query(models.Workout).filter(models.Workout.google_event_id == "evt-1").one()
    )
    assert _sets_of(db, workout.id) == [("aperturas", "20"), ("press banca", "80")]
    assert (
        db.query(models.HealthData).filter(models.HealthData.workout_id == workout.id).count()
        <= 1
    )


@pytest.mark.anyio
async def test_non_root_sync_after_catalog_reset_creates_workout_with_no_sets(
    client, auth_headers, root_headers, db
):
    """After `reset-all` the catalog is empty and only root recreates it: a non-root sync
    keeps the workout but cannot resolve any exercise, so it must not crash or invent sets."""
    user = _user(db)
    _connect_calendar(db, user.id)
    _catalog(db)
    reset = await client.post("/exercises/reset-all", headers=root_headers)
    assert reset.status_code == 200

    resp = await _resync(
        client, auth_headers, _event("evt-1", "[GymHub]\nPecho - Press banca 80kg")
    )

    assert resp.status_code == 200
    workout = db.query(models.Workout).filter(models.Workout.google_event_id == "evt-1").one()
    assert _sets_of(db, workout.id) == []


@pytest.mark.anyio
async def test_resync_with_non_numeric_value_keeps_sets_and_logs_a_warning(
    client, auth_headers, db, caplog
):
    """Calendar import stays tolerant: a value that is not a number never fails the sync."""
    user = _user(db)
    _connect_calendar(db, user.id)
    bench, fly = _catalog(db)
    workout = _workout_with_sets(db, user.id, "evt-1", [(bench, "80"), (fly, "20")])
    description = "[GymHub]\nPecho - Press banca 1,2,3kg\nPecho - Aperturas 20kg"

    with caplog.at_level("WARNING", logger="app.routers.workouts"):
        resp = await _resync(client, auth_headers, _event("evt-1", description))

    assert resp.status_code == 200
    assert _sets_of(db, workout.id) == [("aperturas", "20"), ("press banca", "80")]
    assert "1 kept unchanged" in resp.json()["message"]
    assert any("non-numeric value" in r.getMessage() for r in caplog.records)


@pytest.mark.anyio
async def test_new_workout_import_skips_non_numeric_value_and_keeps_valid_ones(
    client, auth_headers, db
):
    user = _user(db)
    _connect_calendar(db, user.id)
    _catalog(db)
    description = "[GymHub]\nPecho - Press banca 1,2,3kg\nPecho - Aperturas 42'5kg"

    resp = await _resync(client, auth_headers, _event("evt-new", description))

    assert resp.status_code == 200
    workout = db.query(models.Workout).filter(models.Workout.google_event_id == "evt-new").one()
    assert _sets_of(db, workout.id) == [("aperturas", "42.5")]


@pytest.mark.anyio
async def test_resync_with_emptied_description_keeps_existing_sets(client, auth_headers, db):
    """Emptying the event text must never wipe the stored sets."""
    user = _user(db)
    _connect_calendar(db, user.id)
    bench, fly = _catalog(db)
    workout = _workout_with_sets(db, user.id, "evt-1", [(bench, "80"), (fly, "20")])

    resp = await _resync(client, auth_headers, _event("evt-1", "[GymHub]"))

    assert resp.status_code == 200
    assert _sets_of(db, workout.id) == [("aperturas", "20"), ("press banca", "80")]


@pytest.mark.anyio
@pytest.mark.parametrize("bad_line", [
    "Pehco - aperturas 12kg",          # misspelled muscle
    "Pehco - aperturas 3x10",          # misspelled muscle, set notation
    "Pehco - aperturas 40s",           # misspelled muscle, duration
    "Pecho - aperturas 12kg.",         # unreadable weight
    "Pecho - aperturas 1o kg",         # unreadable weight
    "Pecho - aperturas 12kg (easy)",   # unreadable weight
    "Pecho - aperturas 12..5kg",       # unreadable weight
])
async def test_a_line_that_is_not_understood_keeps_every_stored_set(client, auth_headers, db, bad_line):
    user = _user(db)
    _connect_calendar(db, user.id)
    bench, fly = _catalog(db)
    workout = _workout_with_sets(db, user.id, "evt-1", [(bench, "80"), (fly, "20")])
    exercises = db.query(models.Exercise).count()

    resp = await _resync(client, auth_headers, _event("evt-1", f"[GymHub]\nPecho - Press banca 90kg\n{bad_line}"))

    assert resp.status_code == 200 and resp.json()["kept_unchanged"] == 1
    assert resp.json()["unread_lines"] == [{"title": "Chest day", "date": "2026-06-01", "line": bad_line}]
    assert _sets_of(db, workout.id) == [("aperturas", "20"), ("press banca", "80")]
    assert db.query(models.Exercise).count() == exercises


@pytest.mark.anyio
@pytest.mark.parametrize("free_text", ["Gym - bring towel", "Note - arrive 10min early please", "Pecho - x4"])
async def test_free_text_does_not_block_the_sync(client, auth_headers, db, free_text):
    user = _user(db)
    _connect_calendar(db, user.id)
    bench, fly = _catalog(db)
    workout = _workout_with_sets(db, user.id, "evt-1", [(bench, "80"), (fly, "20")])

    resp = await _resync(client, auth_headers, _event("evt-1", f"[GymHub]\nPecho - Press banca 90kg\n{free_text}"))

    assert resp.json()["kept_unchanged"] == 0 and resp.json()["unread_lines"] == []
    assert _sets_of(db, workout.id) == [("press banca", "90")]
