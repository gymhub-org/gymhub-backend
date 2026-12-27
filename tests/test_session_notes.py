"""Optional notes of a session, and the provider named in synced cardio events."""
import uuid
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app import calendar_utils, models

PAYLOAD = {"title": "Pecho", "start_time": "2026-01-01T10:00:00", "end_time": "2026-01-01T11:00:00"}


async def _read(client, auth_headers, workout_id):
    return (await client.get(f"/workouts/{workout_id}", headers=auth_headers)).json()["notes"]


@pytest.mark.anyio
async def test_notes_are_stored_replaced_kept_when_omitted_and_cleared(client, auth_headers):
    created = await client.post("/workouts", json={**PAYLOAD, "notes": "Left shoulder sore"}, headers=auth_headers)
    url, workout_id = f"/workouts/{created.json()['id']}", created.json()["id"]
    assert await _read(client, auth_headers, workout_id) == "Left shoulder sore"

    # A client that does not know the field must not erase it.
    await client.put(url, json={**PAYLOAD, "title": "Back"}, headers=auth_headers)
    await client.patch(url, json={"start_time": "2026-01-02T10:00:00", "end_time": "2026-01-02T11:00:00"},
                       headers=auth_headers)
    assert await _read(client, auth_headers, workout_id) == "Left shoulder sore"

    await client.put(url, json={**PAYLOAD, "notes": "Better"}, headers=auth_headers)
    assert await _read(client, auth_headers, workout_id) == "Better"

    for empty in (None, "   "):
        await client.put(url, json={**PAYLOAD, "notes": empty}, headers=auth_headers)
        assert await _read(client, auth_headers, workout_id) is None


@pytest.mark.anyio
async def test_notes_are_optional_and_bounded(client, db, auth_headers):
    plain = await client.post("/workouts", json=PAYLOAD, headers=auth_headers)
    long = await client.post("/workouts", json={**PAYLOAD, "notes": "x" * 2001}, headers=auth_headers)

    assert plain.json()["notes"] is None and long.status_code == 422
    assert db.query(models.Workout).count() == 1


@pytest.mark.anyio
async def test_notes_are_private_to_their_owner_and_exported_to_them(client, auth_headers, user_b_headers):
    created = await client.post("/workouts", json={**PAYLOAD, "notes": "mine"}, headers=auth_headers)

    other = await client.get(f"/workouts/{created.json()['id']}", headers=user_b_headers)
    export = await client.get("/users/me/export", headers=auth_headers)

    assert other.status_code == 404
    assert export.json()["workouts"][0]["notes"] == "mine"


@pytest.mark.anyio
async def test_a_plan_keeps_the_notes_of_its_workouts(client, auth_headers):
    plan = {"card_id": str(uuid.uuid4()), "workouts": [{**PAYLOAD, "notes": "Deload"}]}

    resp = await client.post("/workouts/plans", json=plan, headers=auth_headers)

    assert resp.json()["workouts"][0]["notes"] == "Deload"


@pytest.mark.anyio
async def test_a_new_cardio_event_names_google_health(client, db, auth_headers):
    user = db.query(models.User).filter(models.User.email == "user@test.com").one()
    workout = models.Workout(user_id=user.id, title="Run", start_time=datetime(2026, 1, 1, 10),
                             end_time=datetime(2026, 1, 1, 11))
    workout.health_data = models.HealthData(activity_name="Run", duration_ms=60_000, calories=10)
    db.add_all([workout, models.UserTokens(user_id=user.id, google_access_token="t", selected_calendar_id="cal")])
    db.commit()
    service = MagicMock()
    service.events.return_value.insert.return_value.execute.return_value = {"id": "evt"}

    with (
        patch("app.routers.workouts.build", return_value=service),
        patch("app.routers.workouts.get_google_credentials", return_value=MagicMock()),
    ):
        await client.post("/workouts/sync-cardio-to-calendar", json={"workout_ids": [workout.id]}, headers=auth_headers)

    description = service.events.return_value.insert.call_args.kwargs["body"]["description"]
    assert "desde Google Health" in description and "Fitbit" not in description


@pytest.mark.parametrize("provider", ["Fitbit", "Google Health"])
def test_both_provider_names_are_read_as_a_synced_activity(db, provider):
    description = f"[GymHub]\nActividad sincronizada automáticamente desde {provider}\nPecho - Press 50kg"

    assert calendar_utils.parse_calendar_description(description, db)["sets"] == []
