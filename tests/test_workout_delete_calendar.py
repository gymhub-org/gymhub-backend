"""Deleting a workout must not leave a Calendar event that the next full sync would re-import."""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from googleapiclient.errors import HttpError

from app import models


def _workout_with_event(db):
    user = db.query(models.User).filter(models.User.email == "user@test.com").first()
    db.add(models.UserTokens(user_id=user.id, google_access_token="t", selected_calendar_id="cal-1"))
    workout = models.Workout(
        user_id=user.id,
        google_event_id="ev-1",
        title="Pecho",
        start_time=datetime(2026, 1, 1, 10),
        end_time=datetime(2026, 1, 1, 11),
    )
    db.add(workout)
    db.commit()
    return workout.id


async def _delete(client, headers, workout_id, error=None):
    service = MagicMock()
    service.events.return_value.delete.return_value.execute.side_effect = error
    with (
        patch("app.services.google_calendar.get_google_credentials", return_value=MagicMock()),
        patch("app.services.google_calendar.build", return_value=service),
    ):
        return await client.delete(f"/workouts/{workout_id}", headers=headers)


def _exists(db, workout_id):
    db.expire_all()
    return db.query(models.Workout).filter(models.Workout.id == workout_id).count() == 1


def _http_error(status):
    response = MagicMock()
    response.status = status
    return HttpError(resp=response, content=b"")


@pytest.mark.anyio
@pytest.mark.parametrize("error", [_http_error(500), TimeoutError()])
async def test_keeps_the_workout_when_google_does_not_delete_the_event(client, auth_headers, db, error):
    workout_id = _workout_with_event(db)

    response = await _delete(client, auth_headers, workout_id, error)

    assert response.status_code == 502
    assert _exists(db, workout_id)


@pytest.mark.anyio
@pytest.mark.parametrize("error", [None, _http_error(404), _http_error(410)])
async def test_deletes_the_workout_when_the_event_is_gone(client, auth_headers, db, error):
    workout_id = _workout_with_event(db)

    response = await _delete(client, auth_headers, workout_id, error)

    assert response.status_code == 200
    assert not _exists(db, workout_id)
