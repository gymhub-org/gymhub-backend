"""``POST /workouts/plans``: a proposed plan becomes planned workouts once, and the chat history says so."""
import uuid
from unittest.mock import MagicMock, patch

import pytest

from app import models

URL = "/workouts/plans"


def _workout(exercise_id, day=1, **extra):
    return {"title": f"Day {day}", "start_time": f"2030-01-0{day}T10:00:00", "end_time": f"2030-01-0{day}T11:00:00",
            "exercise_sets": [{"exercise_id": exercise_id, "reps": 8, "weight_kg": 40, **extra}]}


def _plan(exercise_id, days=2, card_id=None):
    return {"card_id": card_id or str(uuid.uuid4()),
            "workouts": [_workout(exercise_id, day) for day in range(1, days + 1)]}


def _counts(db):
    db.expire_all()
    return db.query(models.Workout).count(), db.query(models.ExerciseSet).count()


@pytest.mark.anyio
async def test_a_plan_creates_planned_workouts_without_a_calendar(client, db, auth_headers, sample_exercise):
    plan = _plan(sample_exercise.id)

    resp = await client.post(URL, json=plan, headers=auth_headers)

    body = resp.json()
    assert resp.status_code == 200 and (body["card_id"], body["replayed"]) == (plan["card_id"], False)
    assert body["calendar"] == {"synced": 0, "failed": 0, "connected": False}
    assert [(w["title"], w["kind"], w["exercise_sets"][0]["is_completed"]) for w in body["workouts"]] == [
        ("Day 1", "planned", False), ("Day 2", "planned", False)]
    listed = await client.get("/workouts", headers=auth_headers)
    assert {w["id"] for w in listed.json()} == {w["id"] for w in body["workouts"]}


@pytest.mark.anyio
async def test_a_repeated_card_returns_the_same_workouts_and_creates_nothing(client, db, auth_headers, sample_exercise):
    plan = _plan(sample_exercise.id)
    first = await client.post(URL, json=plan, headers=auth_headers)

    again = await client.post(URL, json=plan, headers=auth_headers)

    assert again.status_code == 200 and again.json()["replayed"] is True
    assert [w["id"] for w in again.json()["workouts"]] == [w["id"] for w in first.json()["workouts"]]
    assert _counts(db) == (2, 2)


@pytest.mark.anyio
async def test_a_card_of_another_user_is_not_applied_for_this_one(
    client, db, auth_headers, user_b_headers, sample_exercise
):
    plan = _plan(sample_exercise.id, days=1)
    first = await client.post(URL, json=plan, headers=auth_headers)

    other = await client.post(URL, json=plan, headers=user_b_headers)

    assert other.json()["replayed"] is False
    assert other.json()["workouts"][0]["id"] != first.json()["workouts"][0]["id"]


@pytest.mark.anyio
@pytest.mark.parametrize(("broken", "named"), [
    ({"duration_s": 30, "reps": None, "weight_kg": None}, "Workout 2: Set 1:"),
    ({"exercise_id": "missing"}, "Workout 2: Set 1:"),
    ({"is_completed": True}, "Workout 2: Set 1:"),
])
async def test_one_bad_set_writes_nothing(client, db, auth_headers, sample_exercise, broken, named):
    plan = _plan(sample_exercise.id)
    plan["workouts"][1]["exercise_sets"][0].update(broken)

    resp = await client.post(URL, json=plan, headers=auth_headers)

    assert resp.status_code == 422 and resp.json()["detail"].startswith(named)
    assert _counts(db) == (0, 0) and db.query(models.PlanApplication).count() == 0


@pytest.mark.anyio
@pytest.mark.parametrize("body", [
    {"card_id": "not-a-uuid", "workouts": []},
    {"card_id": str(uuid.uuid4()), "workouts": []},
    {"card_id": str(uuid.uuid4()), "workouts": [_workout("x")] * 15},
    {"workouts": [_workout("x")]},
])
async def test_an_invalid_plan_is_rejected(client, db, auth_headers, body):
    resp = await client.post(URL, json=body, headers=auth_headers)

    assert resp.status_code == 422 and _counts(db) == (0, 0)


@pytest.mark.anyio
async def test_applying_a_plan_requires_login(client, db):
    assert (await client.post(URL, json=_plan("x"))).status_code == 401


@pytest.mark.anyio
async def test_a_calendar_failure_keeps_the_workouts_and_is_reported(client, db, auth_headers, sample_exercise):
    user = db.query(models.User).filter(models.User.email == "user@test.com").one()
    db.add(models.UserTokens(user_id=user.id, google_access_token="t", selected_calendar_id="cal"))
    db.commit()
    service = MagicMock()
    service.events.return_value.insert.return_value.execute.side_effect = [{"id": "evt"}, RuntimeError("rejected")]
    plan = _plan(sample_exercise.id)

    with (
        patch("app.services.google_calendar.build", return_value=service),
        patch("app.services.google_calendar.get_google_credentials", return_value=MagicMock()),
    ):
        resp = await client.post(URL, json=plan, headers=auth_headers)
        again = await client.post(URL, json=plan, headers=auth_headers)

    assert resp.json()["calendar"] == {"synced": 1, "failed": 1, "connected": True}
    assert [w["calendar_sync"] for w in resp.json()["workouts"]] == ["written", "failed"]
    assert again.json()["calendar"] == {"synced": 1, "failed": 1, "connected": True}
    assert _counts(db) == (2, 2) and service.events.return_value.insert.call_count == 2


@pytest.mark.anyio
async def test_the_history_says_which_plan_was_applied(client, db, auth_headers, sample_exercise):
    applied, ignored = str(uuid.uuid4()), str(uuid.uuid4())
    cards = [{"id": applied, "kind": "weekly_plan", "data": {}},
             {"id": ignored, "kind": "weekly_plan", "data": {}, "state": {"applied": True}},
             {"id": applied, "kind": "chart", "data": {}}]
    await client.post("/assistant/history", json={"role": "assistant", "content": "plan", "cards": cards},
                      headers=auth_headers)
    created = await client.post(URL, json=_plan(sample_exercise.id, card_id=applied), headers=auth_headers)

    history = await client.get("/assistant/history", headers=auth_headers)

    plan, other, chart = history.json()[0]["cards"]
    assert plan["state"]["applied"] is True and plan["state"]["applied_at"].endswith("Z")
    assert plan["state"]["workout_ids"] == [w["id"] for w in created.json()["workouts"]]
    assert "state" not in other and "state" not in chart

    await client.delete("/assistant/history", headers=auth_headers)
    assert db.query(models.PlanApplication).count() == 1
