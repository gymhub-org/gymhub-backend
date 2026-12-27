"""A rejected Calendar write is reported and retried, and never loses the saved workout."""
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from app import models
from app.health_sync.bulk import _BulkRun
from app.services.google_calendar import CalendarWrite

PAYLOAD = {"title": "Pecho", "start_time": "2026-01-01T10:00:00", "end_time": "2026-01-01T11:00:00"}


def _connect(db, **columns):
    user = db.query(models.User).filter(models.User.email == "user@test.com").one()
    tokens = models.UserTokens(user_id=user.id, **columns)
    db.add(tokens)
    db.commit()
    return user, tokens


def _google(error=None):
    service = MagicMock()
    events = service.events.return_value
    for call in (events.insert, events.update):
        call.return_value.execute.return_value = {"id": "evt"}
        call.return_value.execute.side_effect = error
    return (
        patch("app.services.google_calendar.build", return_value=service),
        patch("app.services.google_calendar.get_google_credentials",
              side_effect=lambda tokens, db: MagicMock() if tokens.google_access_token else None),
    )


async def _create_then_edit(client, auth_headers):
    created = await client.post("/workouts", json=PAYLOAD, headers=auth_headers)
    url = f"/workouts/{created.json()['id']}"
    replaced = await client.put(url, json={**PAYLOAD, "title": "Back"}, headers=auth_headers)
    moved = await client.patch(
        url, json={"start_time": "2026-01-02T10:00:00", "end_time": "2026-01-02T11:00:00"}, headers=auth_headers
    )
    return [created, replaced, moved]


@pytest.mark.anyio
@pytest.mark.parametrize(("error", "state"), [(None, "written"), (RuntimeError("rejected"), "failed")])
async def test_create_and_edit_report_what_happened_in_calendar(client, db, auth_headers, error, state):
    _connect(db, google_access_token="token", selected_calendar_id="cal")
    build, credentials = _google(error)

    with build, credentials:
        responses = await _create_then_edit(client, auth_headers)

    assert [(r.status_code, r.json()["calendar_sync"]) for r in responses] == [(200, state)] * 3
    saved = db.query(models.Workout).one()
    db.refresh(saved)
    assert (saved.title, saved.start_time.day) == ("Back", 2)


@pytest.mark.anyio
@pytest.mark.parametrize("columns", [None, {}, {"selected_calendar_id": "cal"}])
async def test_without_calendar_there_is_nothing_to_warn_about(client, db, auth_headers, columns):
    if columns is not None:
        _connect(db, **columns)
    build, credentials = _google(RuntimeError("never called"))

    with build, credentials:
        responses = await _create_then_edit(client, auth_headers)

    assert [r.json()["calendar_sync"] for r in responses] == ["skipped"] * 3


def test_a_failed_retroactive_fix_is_retried_by_the_next_sync(db):
    user = models.User(email="user@test.com", name="Test User")
    db.add(user)
    db.commit()
    tokens = models.UserTokens(user_id=user.id, selected_calendar_id="cal")
    workout = models.Workout(
        user_id=user.id, google_event_id="evt", title="Pecho",
        start_time=datetime(2026, 1, 1, 10), end_time=datetime(2026, 1, 1, 11),
    )
    workout.health_data = models.HealthData(activity_name="Weights", provider_log_id="log")
    db.add_all([tokens, workout])
    db.commit()
    push = MagicMock(side_effect=[CalendarWrite.FAILED, CalendarWrite.WRITTEN])

    for applied in (False, True, True):
        run = _BulkRun(db, user.id, tokens, None, datetime.now(timezone.utc), "id", push)
        run.retroactive_calendar_fix(set())
        db.refresh(workout.health_data)
        assert workout.health_data.calendar_fix_applied is applied

    assert push.call_count == 2
