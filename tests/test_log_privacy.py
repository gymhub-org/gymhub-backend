"""Logs never carry emails, workout titles, health values or the text of external exceptions."""
import logging
from datetime import datetime
from unittest.mock import MagicMock, patch

import httplib2
import pytest
from googleapiclient.errors import HttpError

from app import models
from app.log_safety import RedactExceptionMessages, describe_error
from app.services.google_calendar import delete_event, update_google_calendar_event

EMAIL = "user@test.com"
TITLE = "Private title about my knee"
LEAK = f"provider echoed {EMAIL} / {TITLE}"


def _connect(db):
    user = db.query(models.User).filter(models.User.email == EMAIL).one()
    tokens = models.UserTokens(
        user_id=user.id, google_access_token="a", google_refresh_token="r", selected_calendar_id="cal"
    )
    db.add(tokens)
    db.commit()
    return user, tokens


def _assert_clean(caplog):
    assert caplog.records, "the error path must still log something"
    for private in (EMAIL, TITLE, "provider echoed"):
        assert private not in caplog.text


def _http_error(status):
    content = f'{{"error": {{"message": "{LEAK}"}}}}'.encode()
    return HttpError(httplib2.Response({"status": status}), content)


@pytest.mark.anyio
@pytest.mark.parametrize("error", [_http_error(403), _http_error(500), RuntimeError(LEAK)], ids=["403", "500", "other"])
async def test_calendar_list_errors_log_no_personal_data(client, auth_headers, db, caplog, error):
    _connect(db)
    service = MagicMock()
    service.calendarList.return_value.list.return_value.execute.side_effect = error

    with (
        caplog.at_level("DEBUG", logger="app"),
        patch("app.routers.workouts.get_google_credentials", return_value=MagicMock()),
        patch("app.routers.workouts.build", return_value=service),
    ):
        resp = await client.get("/workouts/calendars", headers=auth_headers)

    assert resp.status_code in (401, 500)
    _assert_clean(caplog)


@pytest.mark.anyio
async def test_calendar_write_and_delete_errors_log_no_personal_data(client, auth_headers, db, caplog):
    user, tokens = _connect(db)
    workout = models.Workout(user_id=user.id, title=TITLE, start_time=datetime(2026, 1, 1, 10),
                             end_time=datetime(2026, 1, 1, 11), google_event_id="evt")
    db.add(workout)
    db.commit()
    service = MagicMock()
    service.events.return_value.get.return_value.execute.side_effect = _http_error(500)
    service.events.return_value.delete.return_value.execute.side_effect = _http_error(500)

    with (
        caplog.at_level("DEBUG", logger="app"),
        patch("app.services.google_calendar.get_google_credentials", return_value=MagicMock()),
        patch("app.services.google_calendar.build", return_value=service),
    ):
        update_google_calendar_event(db, tokens, workout)
        assert delete_event(db, tokens, "evt") is False

    _assert_clean(caplog)


@pytest.mark.anyio
async def test_calendar_import_logs_no_titles_exercise_names_or_values(client, auth_headers, db, caplog):
    _connect(db)
    db.add(models.Muscle(name="pecho"))
    db.commit()
    service = MagicMock()
    service.events.return_value.list.return_value.execute.return_value = {
        "items": [
            {
                "id": "evt-1",
                "summary": TITLE,
                "start": {"dateTime": "2026-01-01T10:00:00Z"},
                "end": {"dateTime": "2026-01-01T11:00:00Z"},
                "description": "[GymHub]\nPecho - Zzprivate press 1,2,3kg\nPecho - Qqsecret fly 20kg",
            }
        ],
        "nextSyncToken": "next",
    }

    with (
        caplog.at_level("DEBUG", logger="app"),
        patch("app.calendar_sync.service.get_google_credentials", return_value=MagicMock()),
        patch("app.calendar_sync.service.build", return_value=service),
    ):
        resp = await client.post("/workouts/sync-all", headers=auth_headers)

    assert resp.status_code == 200
    assert any(r.name == "app.calendar_import.sets" for r in caplog.records)
    for private in (EMAIL, TITLE, "zzprivate", "qqsecret", "1,2,3"):
        assert private.lower() not in caplog.text.lower()


def test_describe_error_keeps_the_type_and_status_only():
    assert describe_error(_http_error(403)) == "HttpError status=403"
    assert describe_error(RuntimeError(LEAK)) == "RuntimeError"


def test_server_traceback_logs_drop_exception_messages():
    """Uvicorn logs unhandled exceptions itself, with a message that may repeat SQL parameters."""
    try:
        try:
            raise ValueError(LEAK)
        except ValueError as cause:
            raise RuntimeError(LEAK) from cause
    except RuntimeError as error:
        record = logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI application\n",
                                   None, (type(error), error, error.__traceback__))

    assert RedactExceptionMessages().filter(record) is True
    text = logging.Formatter().format(record)

    assert "provider echoed" not in text
    assert "RuntimeError" in text and "ValueError" in text
    assert "test_log_privacy.py" in text


def test_the_redaction_is_installed_on_the_server_loggers():
    import app.main  # noqa: F401

    for name in ("uvicorn.error", "app.main"):
        assert any(isinstance(f, RedactExceptionMessages) for f in logging.getLogger(name).filters)
