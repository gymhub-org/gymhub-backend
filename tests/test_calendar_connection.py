"""Connecting and disconnecting Google Calendar (``/auth/calendar``)."""
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, text

from app import models

EMAIL = "user@test.com"
BASE = "https://www.googleapis.com/auth/calendar"
THREE_SCOPES = f"openid {BASE}.events {BASE}.calendarlist.readonly {BASE}.app.created"
ROOT = Path(__file__).resolve().parent.parent


def _user(db, email=EMAIL):
    return db.query(models.User).filter_by(email=email).one()


def _connected(db, email=EMAIL, google_id="g-1"):
    tokens = models.UserTokens(
        user_id=_user(db, email).id, google_id=google_id, google_access_token="access",
        google_refresh_token="refresh", selected_calendar_id="cal", google_calendar_sync_token="sync",
    )
    db.add(tokens)
    db.commit()
    return tokens


def _calendar_fields(tokens):
    return (tokens.google_access_token, tokens.google_refresh_token,
            tokens.selected_calendar_id, tokens.google_calendar_sync_token)


class _Google:
    """Patches the code exchange and the id token check of one Google account."""

    def __init__(self, email=EMAIL, sub="g-1", scope=THREE_SCOPES, status=200):
        body = {"access_token": "new-access", "refresh_token": "new-refresh", "id_token": "x", "scope": scope}
        self.post = patch("app.routers.auth_routes.requests.post",
                          return_value=MagicMock(status_code=status, json=lambda: body, text="secret body"))
        self.verify = patch("app.routers.auth_routes.id_token.verify_oauth2_token",
                            return_value={"email": email, "sub": sub, "email_verified": True})

    def __enter__(self):
        self.post.__enter__()
        self.verify.__enter__()

    def __exit__(self, *args):
        self.verify.__exit__(*args)
        self.post.__exit__(*args)


@pytest.mark.anyio
async def test_connect_stores_the_tokens_of_the_signed_in_account(client, db, auth_headers):
    with _Google():
        resp = await client.post("/auth/calendar", json={"code": "c"}, headers=auth_headers)

    assert resp.status_code == 200 and resp.json()["email"] == EMAIL
    tokens = db.query(models.UserTokens).one()
    assert (tokens.google_access_token, tokens.google_refresh_token, tokens.google_id) == (
        "new-access", "new-refresh", "g-1")


@pytest.mark.anyio
@pytest.mark.parametrize("other", [{"email": "other@test.com", "sub": "g-2"}, {"sub": "g-2"}])
async def test_connect_rejects_another_google_account_and_stores_nothing(client, db, auth_headers, other):
    _connected(db)

    with _Google(**other):
        resp = await client.post("/auth/calendar", json={"code": "c"}, headers=auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "GOOGLE_ACCOUNT_MISMATCH"
    db.expire_all()
    assert _calendar_fields(db.query(models.UserTokens).one()) == ("access", "refresh", "cal", "sync")
    assert [u.email for u in db.query(models.User)] == [EMAIL], "the other account is not registered"


@pytest.mark.anyio
async def test_connect_compares_emails_when_no_google_id_is_stored(client, db, auth_headers):
    with _Google(email="other@test.com", sub="g-2"):
        resp = await client.post("/auth/calendar", json={"code": "c"}, headers=auth_headers)

    assert resp.status_code == 409
    assert db.query(models.UserTokens).count() == 0 and db.query(models.User).count() == 1


@pytest.mark.anyio
async def test_connect_needs_every_calendar_scope(client, db, auth_headers):
    with _Google(scope=f"openid {BASE}.events"):
        resp = await client.post("/auth/calendar", json={"code": "c"}, headers=auth_headers)

    assert resp.status_code == 400 and resp.json()["code"] == "CALENDAR_SCOPE_MISSING"
    assert db.query(models.UserTokens).count() == 0


@pytest.mark.anyio
async def test_connect_and_disconnect_validate_input_and_require_login(client, db, auth_headers):
    assert (await client.post("/auth/calendar", json={}, headers=auth_headers)).status_code == 422
    with _Google(status=400):
        refused = await client.post("/auth/calendar", json={"code": "bad"}, headers=auth_headers)
    assert refused.status_code == 400
    assert (await client.post("/auth/calendar", json={"code": "c"})).status_code == 401
    assert (await client.delete("/auth/calendar")).status_code == 401


@pytest.mark.anyio
async def test_signing_in_without_calendar_scope_does_not_reconnect(client, db, auth_headers):
    with _Google(scope="openid email profile"):
        resp = await client.post("/auth/google", json={"code": "c"})

    assert resp.status_code == 200
    tokens = db.query(models.UserTokens).one()
    assert tokens.google_access_token is None and tokens.google_refresh_token is None
    assert tokens.google_id == "g-1"


@pytest.mark.anyio
async def test_disconnect_revokes_and_clears_only_this_user(client, db, auth_headers, user_b_headers):
    _connected(db)
    other = _connected(db, "user-b@test.com", "g-2")

    with patch("app.routers.auth_routes.requests.post") as post:
        resp = await client.delete("/auth/calendar", headers=auth_headers)

    assert resp.status_code == 200 and resp.json()["code"] == "CALENDAR_DISCONNECTED"
    assert post.call_args.kwargs["data"] == {"token": "refresh"}
    db.expire_all()
    mine = db.query(models.UserTokens).filter_by(user_id=_user(db).id).one()
    assert _calendar_fields(mine) == (None, None, None, None)
    assert _calendar_fields(other) == ("access", "refresh", "cal", "sync")


@pytest.mark.anyio
async def test_disconnect_works_when_google_is_unreachable(client, db, auth_headers):
    _connected(db)

    with patch("app.routers.auth_routes.requests.post", side_effect=OSError("down")):
        resp = await client.delete("/auth/calendar", headers=auth_headers)

    assert resp.status_code == 200
    db.expire_all()
    assert _calendar_fields(db.query(models.UserTokens).one()) == (None, None, None, None)


@pytest.mark.anyio
async def test_workouts_are_saved_edited_and_deleted_without_calling_google_after_disconnecting(
    client, db, auth_headers
):
    _connected(db)
    with patch("app.routers.auth_routes.requests.post"):
        await client.delete("/auth/calendar", headers=auth_headers)

    body = {"title": "Pecho", "start_time": "2026-01-01T10:00:00", "end_time": "2026-01-01T11:00:00",
            "exercise_sets": []}
    with (
        patch("app.services.google_calendar.build") as build,
        patch("app.services.google_calendar.GoogleAuthRequest") as refresh,
    ):
        created = await client.post("/workouts", json=body, headers=auth_headers)
        url = f"/workouts/{created.json()['id']}"
        edited = await client.put(url, json={**body, "title": "Espalda"}, headers=auth_headers)
        deleted = await client.delete(url, headers=auth_headers)

    assert [created.status_code, edited.status_code, deleted.status_code] == [200, 200, 200]
    assert edited.json()["title"] == "Espalda"
    assert not build.called and not refresh.called
    assert db.query(models.Workout).count() == 0


@pytest.mark.anyio
async def test_reconnecting_runs_a_full_sync_without_duplicates_or_pruning(client, db, auth_headers):
    _connected(db)
    start = datetime(2026, 6, 1, 10)
    db.add(models.Workout(user_id=_user(db).id, title="Pecho", start_time=start,
                          end_time=datetime(2026, 6, 1, 11), google_event_id="evt-1"))
    db.commit()
    with patch("app.routers.auth_routes.requests.post"):
        await client.delete("/auth/calendar", headers=auth_headers)
    with _Google():
        await client.post("/auth/calendar", json={"code": "c"}, headers=auth_headers)

    service = MagicMock()
    event = {"id": "evt-1", "summary": "Pecho", "description": "[GymHub]",
             "start": {"dateTime": "2026-06-01T10:00:00Z"}, "end": {"dateTime": "2026-06-01T11:00:00Z"}}
    service.events.return_value.list.return_value.execute.return_value = {"items": [event], "nextSyncToken": "n"}
    with (
        patch("app.calendar_sync.service.get_google_credentials", return_value=MagicMock()),
        patch("app.calendar_sync.service.build", return_value=service),
    ):
        first = await client.post("/workouts/sync-all", headers=auth_headers)
        # Before the calendar is chosen again, a sync reads "primary": the events of the other one are not there.
        db.query(models.UserTokens).one().google_calendar_sync_token = None
        db.commit()
        service.events.return_value.list.return_value.execute.return_value = {"items": []}
        service.events.return_value.get.return_value.execute.return_value = {"status": "cancelled"}
        second = await client.post("/workouts/sync-all", headers=auth_headers)

    assert first.json()["sync_type"] == "full" and second.json()["deleted"] == 0
    assert db.query(models.Workout).count() == 1


def test_no_plain_calendar_token_is_left_after_the_migration_command(tmp_path):
    url = f"sqlite:///{tmp_path}/legacy.db"
    env = {**os.environ, "DATABASE_URL": url}
    command = [sys.executable, "-m", "app.migrate"]
    subprocess.run(command, cwd=ROOT, env=env, check=True)
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, email, is_root) VALUES ('u', 'old@test.com', 0)"))
        conn.execute(text("INSERT INTO user_tokens (id, user_id, google_access_token, google_refresh_token) "
                          "VALUES ('t', 'u', 'plain-access', 'plain-refresh')"))

    subprocess.run(command, cwd=ROOT, env=env, check=True)

    with engine.connect() as conn:
        stored = conn.execute(text("SELECT google_access_token, google_refresh_token FROM user_tokens")).one()
    assert all(value.startswith("gAAAAA") for value in stored)


# Revoking one token removes every grant of the Google Cloud project, and both clients are in it.
@pytest.mark.anyio
@pytest.mark.parametrize("health_connected", [False, True])
async def test_disconnecting_calendar_revokes_only_without_a_connected_health(client, db, auth_headers, health_connected):
    tokens = _connected(db)
    if health_connected:
        tokens.health_refresh_token = "health"
        db.commit()

    with patch("app.routers.auth_routes.requests.post") as post:
        resp = await client.delete("/auth/calendar", headers=auth_headers)

    assert resp.json()["revoked_at_google"] is not health_connected
    assert post.called is not health_connected
    db.expire_all()
    stored = db.query(models.UserTokens).one()
    assert _calendar_fields(stored) == (None, None, None, None)
    assert stored.health_refresh_token == ("health" if health_connected else None)


@pytest.mark.anyio
@pytest.mark.parametrize("calendar_connected", [False, True])
async def test_disconnecting_health_revokes_only_without_a_connected_calendar(
    client, db, auth_headers, calendar_connected
):
    db.add(models.UserTokens(user_id=_user(db).id, health_refresh_token="health",
                             google_refresh_token="refresh" if calendar_connected else None))
    db.commit()

    with patch("app.health.google_health.GoogleHealthProvider.revoke", return_value=True) as revoke:
        resp = await client.delete("/auth/health", headers=auth_headers)

    assert resp.json()["revoked_at_google"] is not calendar_connected
    assert revoke.called is not calendar_connected
    db.expire_all()
    stored = db.query(models.UserTokens).one()
    assert stored.health_refresh_token is None
    assert stored.google_refresh_token == ("refresh" if calendar_connected else None)


@pytest.mark.anyio
async def test_a_refused_revocation_is_reported(client, db, auth_headers):
    _connected(db)

    with patch("app.routers.auth_routes.requests.post", return_value=MagicMock(ok=False, status_code=400)):
        resp = await client.delete("/auth/calendar", headers=auth_headers)

    assert resp.status_code == 200 and resp.json()["revoked_at_google"] is False
