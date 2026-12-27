"""``PATCH /workouts/{id}`` moves a workout in time and touches nothing else."""
from unittest.mock import patch

import pytest

from app import models

NEW_TIMES = {"start_time": "2026-05-02T18:00:00", "end_time": "2026-05-02T19:15:00"}


async def _create(client, headers, exercise_id):
    resp = await client.post(
        "/workouts",
        headers=headers,
        json={
            "title": "Pecho",
            "start_time": "2026-05-01T10:00:00",
            "end_time": "2026-05-01T11:00:00",
            "exercise_sets": [{"exercise_id": exercise_id, "value": "50", "measurement": "kg", "is_completed": True}],
        },
    )
    return resp.json()


@pytest.mark.anyio
async def test_patch_moves_the_workout_and_keeps_title_and_sets(client, auth_headers, sample_exercise):
    created = await _create(client, auth_headers, sample_exercise.id)

    resp = await client.patch(f"/workouts/{created['id']}", headers=auth_headers, json=NEW_TIMES)

    assert resp.status_code == 200
    body = resp.json()
    assert (body["start_time"], body["end_time"]) == (NEW_TIMES["start_time"], NEW_TIMES["end_time"])
    assert body["title"] == "Pecho"
    assert [s["id"] for s in body["exercise_sets"]] == [s["id"] for s in created["exercise_sets"]]


@pytest.mark.anyio
async def test_patch_rejects_an_end_before_the_start(client, auth_headers, sample_exercise):
    created = await _create(client, auth_headers, sample_exercise.id)

    resp = await client.patch(
        f"/workouts/{created['id']}",
        headers=auth_headers,
        json={"start_time": "2026-05-02T18:00:00", "end_time": "2026-05-02T17:00:00"},
    )

    assert resp.status_code == 422


@pytest.mark.anyio
async def test_patch_unknown_workout_is_404(client, auth_headers):
    resp = await client.patch("/workouts/nope", headers=auth_headers, json=NEW_TIMES)
    assert resp.status_code == 404


@pytest.mark.anyio
async def test_patch_requires_auth(client):
    resp = await client.patch("/workouts/nope", json=NEW_TIMES)
    assert resp.status_code == 401


@pytest.mark.anyio
async def test_patch_writes_the_new_times_back_to_calendar(client, auth_headers, db, sample_exercise):
    created = await _create(client, auth_headers, sample_exercise.id)
    user = db.query(models.User).filter(models.User.email == "user@test.com").first()
    db.add(models.UserTokens(user_id=user.id, google_access_token="t", selected_calendar_id="cal"))
    db.commit()

    with patch("app.routers.workouts.update_google_calendar_event", return_value="written") as write_back:
        resp = await client.patch(f"/workouts/{created['id']}", headers=auth_headers, json=NEW_TIMES)

    assert resp.status_code == 200
    written = write_back.call_args.args[2]
    assert written.start_time.isoformat() == NEW_TIMES["start_time"]
