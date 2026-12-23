"""Regression tests for destructive Google Calendar sync behavior (audit C1, C3).

Each test asserts an explicit oracle: the database state read back after the sync,
not just the HTTP status of the response.
"""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from googleapiclient.errors import HttpError as GHttpError

from app import models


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
        patch("app.routers.workouts.get_google_credentials", return_value=MagicMock()),
        patch("app.routers.workouts.build", return_value=svc),
    ):
        return await client.get("/workouts/sync-all", headers=headers)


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
