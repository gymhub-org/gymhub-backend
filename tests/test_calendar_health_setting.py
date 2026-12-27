"""The ``calendar_health_metrics`` setting: health values reach Google Calendar only when it is on."""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app import models

START, END = datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11)
ROUTE = "/users/me/calendar-health-metrics"
CLEANUP = "/workouts/calendar-health-cleanup"
BLOCK = "[GymHub]\nPecho - Press 50kg\n\n[Health]\nCalorias: 300 kcal\nFC Media: 120 bpm\nDuracion: 60 min\nmy note"


def _workout(db, health=True, email="user@test.com", event_id="evt"):
    user = db.query(models.User).filter_by(email=email).one()
    if not db.query(models.UserTokens).filter_by(user_id=user.id).first():
        db.add(models.UserTokens(user_id=user.id, google_access_token="acc", selected_calendar_id="cal"))
    workout = models.Workout(user_id=user.id, title="Pecho", start_time=START, end_time=END,
                             google_event_id=event_id)
    if health:
        workout.health_data = models.HealthData(calories=300, heart_rate_avg=120, duration_ms=3_600_000)
    db.add(workout)
    db.commit()
    return workout


def _service(description=BLOCK):
    service = MagicMock()
    service.events.return_value.get.return_value.execute.return_value = {"description": description}
    service.events.return_value.insert.return_value.execute.return_value = {"id": "new"}
    service.events.return_value.update.return_value.execute.return_value = {"id": "evt"}
    return service


@pytest.fixture
def google():
    service = _service()
    with (
        patch("app.services.google_calendar.build", return_value=service),
        patch("app.services.calendar_health.build", return_value=service),
        patch("app.routers.workouts.build", return_value=service),
        patch("app.services.calendar_health.get_google_credentials", return_value=MagicMock()),
        patch("app.routers.workouts.get_google_credentials", return_value=MagicMock()),
    ):
        yield service.events.return_value


@pytest.mark.anyio
async def test_the_setting_is_off_by_default_and_can_be_read_back(client, auth_headers):
    assert (await client.get("/auth/me", headers=auth_headers)).json()["calendar_health_metrics"] is False

    resp = await client.put(ROUTE, json={"calendar_health_metrics": True}, headers=auth_headers)

    assert resp.json() == {"calendar_health_metrics": True}
    assert (await client.get("/auth/me", headers=auth_headers)).json()["calendar_health_metrics"] is True
    assert (await client.put(ROUTE, json={}, headers=auth_headers)).status_code == 422
    assert (await client.put(ROUTE, json={"calendar_health_metrics": True})).status_code == 401


@pytest.mark.anyio
async def test_the_setting_of_one_user_does_not_change_another(client, auth_headers, user_b_headers):
    await client.put(ROUTE, json={"calendar_health_metrics": True}, headers=auth_headers)

    assert (await client.get("/auth/me", headers=user_b_headers)).json()["calendar_health_metrics"] is False


@pytest.mark.anyio
@pytest.mark.parametrize("enabled", [False, True])
async def test_health_values_reach_the_event_only_when_enabled(client, db, auth_headers, google, enabled):
    from app.services.google_calendar import update_google_calendar_event

    workout = _workout(db)
    await client.put(ROUTE, json={"calendar_health_metrics": enabled}, headers=auth_headers)
    db.expire_all()

    with patch("app.services.google_calendar.get_google_credentials", return_value=MagicMock()):
        update_google_calendar_event(db, db.query(models.UserTokens).one(), workout, workout.health_data)

    description = google.update.call_args.kwargs["body"]["description"]
    assert ("Calorias" in description) is enabled and ("120 bpm" in description) is enabled


@pytest.mark.anyio
@pytest.mark.parametrize("enabled", [False, True])
async def test_events_created_from_health_activities_follow_the_setting(client, db, auth_headers, google, enabled):
    workout = _workout(db, event_id=None)
    workout.health_data.distance_km = 5
    workout.health_data.activity_name = "Running"
    db.commit()
    await client.put(ROUTE, json={"calendar_health_metrics": enabled}, headers=auth_headers)

    resp = await client.post("/workouts/sync-cardio-to-calendar", json={"workout_ids": [workout.id]},
                             headers=auth_headers)

    assert resp.status_code == 200
    description = google.insert.call_args.kwargs["body"]["description"]
    assert ("Calorias" in description) is enabled and ("Distancia" in description) is enabled


@pytest.mark.anyio
async def test_importing_an_event_without_the_block_keeps_the_stored_health_data(client, db, auth_headers):
    _workout(db)
    event = {"id": "evt", "summary": "Pecho", "description": "[GymHub]",
             "start": {"dateTime": "2026-01-01T10:00:00Z"}, "end": {"dateTime": "2026-01-01T11:00:00Z"}}
    service = MagicMock()
    service.events.return_value.list.return_value.execute.return_value = {"items": [event]}
    with (
        patch("app.calendar_sync.service.get_google_credentials", return_value=MagicMock()),
        patch("app.calendar_sync.service.build", return_value=service),
    ):
        assert (await client.post("/workouts/sync-all", headers=auth_headers)).status_code == 200

    db.expire_all()
    assert db.query(models.HealthData).one().calories == 300


@pytest.mark.anyio
async def test_cleanup_is_a_dry_run_by_default(client, db, auth_headers, google):
    _workout(db)

    resp = await client.post(CLEANUP, json={}, headers=auth_headers)

    assert resp.json() == {"dry_run": True, "checked": 1, "found": 1, "cleaned": 0, "failed": 0,
                           "next_cursor": None}
    google.patch.assert_not_called()


@pytest.mark.anyio
async def test_cleanup_removes_only_the_block_and_keeps_the_data(client, db, auth_headers, google):
    _workout(db, health=False)

    resp = await client.post(CLEANUP, json={"dry_run": False}, headers=auth_headers)

    assert resp.json()["cleaned"] == 1
    assert google.patch.call_args.kwargs["body"] == {"description": "[GymHub]\nPecho - Press 50kg\n\nmy note"}
    db.expire_all()
    assert db.query(models.HealthData).one().calories == 300, "stored before it left the event"


@pytest.mark.anyio
async def test_cleanup_goes_in_batches_over_the_users_own_events(client, db, auth_headers, user_b_headers, google):
    _workout(db, event_id="a")
    _workout(db, event_id="b")
    _workout(db, email="user-b@test.com", event_id="other")

    first = (await client.post(CLEANUP, json={"limit": 1}, headers=auth_headers)).json()
    second = (await client.post(CLEANUP, json={"limit": 1, "after": first["next_cursor"]},
                                headers=auth_headers)).json()

    assert first["checked"] == second["checked"] == 1 and second["next_cursor"] is None
    assert sorted(c.kwargs["eventId"] for c in google.get.call_args_list) == ["a", "b"]


@pytest.mark.anyio
async def test_cleanup_refuses_while_the_setting_is_on_and_validates(client, db, auth_headers, google):
    _workout(db)
    assert (await client.post(CLEANUP, json={"limit": 0}, headers=auth_headers)).status_code == 422
    assert (await client.post(CLEANUP, json={})).status_code == 401
    await client.put(ROUTE, json={"calendar_health_metrics": True}, headers=auth_headers)

    resp = await client.post(CLEANUP, json={}, headers=auth_headers)

    assert resp.status_code == 409 and resp.json()["code"] == "CALENDAR_HEALTH_METRICS_ON"
    google.get.assert_not_called()


class _Calendar:
    """A calendar that keeps what is patched, so a later sync reads the cleaned events."""

    def __init__(self, description):
        self.event = {"id": "evt", "summary": "Pecho", "description": description,
                      "start": {"dateTime": "2026-01-01T10:00:00Z"}, "end": {"dateTime": "2026-01-01T11:00:00Z"}}
        self.service = MagicMock()
        events = self.service.events.return_value
        events.get.return_value.execute.side_effect = lambda: dict(self.event)
        events.list.return_value.execute.side_effect = lambda: {"items": [dict(self.event)], "nextSyncToken": "next"}
        events.patch.side_effect = self._patch

    def _patch(self, calendarId, eventId, body):
        self.event.update(body)
        return MagicMock()


HEALTH_FIELDS = ("calories", "heart_rate_avg", "duration_ms", "distance_km", "azm_peak", "activity_name")
FULL_BLOCK = ("\n\n[Health]\nCalorias: 300 kcal\nFC Media: 120 bpm\nDuracion: 60 min\nActividad: Running\n"
              "AZM Fat Burn: 1\nAZM Cardio: 2\nAZM Peak: 3\nDistancia: 5.00 km")


@pytest.mark.anyio
@pytest.mark.parametrize("head", [
    "[GymHub]\nPecho - Press 50kg",
    "[GymHub]\nActividad sincronizada automáticamente desde Fitbit",
])
@pytest.mark.parametrize("already_stored", ["all", "nothing", "all but the distance"])
async def test_cleanup_then_incremental_and_full_sync_keep_the_health_data(
    client, db, auth_headers, head, already_stored
):
    workout = _workout(db, health=False)
    if already_stored != "nothing":
        workout.health_data = models.HealthData(
            calories=300, heart_rate_avg=120, duration_ms=3_600_000, azm_peak=3, activity_name="Running",
            distance_km=5.0 if already_stored == "all" else 0.0)
        db.commit()
    calendar = _Calendar(head + FULL_BLOCK)
    expected = (300, 120, 3_600_000, 5.0, 3, "Running")

    def stored():
        db.expire_all()
        health = db.query(models.HealthData).one()
        return tuple(getattr(health, name) for name in HEALTH_FIELDS)

    with (
        patch("app.services.calendar_health.build", return_value=calendar.service),
        patch("app.services.calendar_health.get_google_credentials", return_value=MagicMock()),
        patch("app.calendar_sync.service.build", return_value=calendar.service),
        patch("app.calendar_sync.service.get_google_credentials", return_value=MagicMock()),
    ):
        cleaned = await client.post(CLEANUP, json={"dry_run": False}, headers=auth_headers)
        assert cleaned.json()["cleaned"] == 1 and "Calorias" not in calendar.event["description"]
        assert stored() == expected

        db.query(models.UserTokens).one().google_calendar_sync_token = "token"
        db.commit()
        incremental = await client.post("/workouts/sync-all", headers=auth_headers)
        assert incremental.json()["sync_type"] == "incremental" and stored() == expected

        db.query(models.UserTokens).one().google_calendar_sync_token = None
        db.commit()
        full = await client.post("/workouts/sync-all", headers=auth_headers)
        assert full.json()["sync_type"] == "full" and full.json()["deleted"] == 0
        assert stored() == expected
