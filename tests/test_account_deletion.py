"""``DELETE /users/me``: nothing of the account is left, whatever Google does."""
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import String, func, select

from app import models

START, END = datetime(2026, 1, 1, 10), datetime(2026, 1, 1, 11)
BODY = {"confirm": "DELETE"}


def _seed(db, email):
    """One row of the user in every table that belongs to a user."""
    user = db.query(models.User).filter_by(email=email).one()
    muscle = db.query(models.Muscle).first() or models.Muscle(name="pecho")
    exercise = db.query(models.Exercise).first() or models.Exercise(name="press", muscle=muscle)
    db.add_all([muscle, exercise])
    db.flush()
    workout = models.Workout(user_id=user.id, title="Pecho", start_time=START, end_time=END,
                             google_event_id=f"ours-{user.id}", google_event_created=True)
    imported = models.Workout(user_id=user.id, title="Mine", start_time=START, end_time=END,
                              google_event_id=f"imported-{user.id}")
    workout.exercise_sets = [models.ExerciseSet(exercise_id=exercise.id, value="1", measurement="kg")]
    workout.health_data = models.HealthData(calories=1)
    db.add_all([
        workout,
        imported,
        models.UserTokens(user_id=user.id, google_access_token="acc", google_refresh_token=f"ref-{user.id}",
                          health_refresh_token="health"),
        models.SleepLog(user_id=user.id, date="2026-01-01"),
        models.DailyHealth(user_id=user.id, date="2026-01-01"),
        models.WeightLog(user_id=user.id, date="2026-01-01", weight_kg=70),
        models.UserFeedback(user_id=user.id, message="hi"),
        models.ChatMessage(user_id=user.id, role="user", content="hi"),
        models.ChatUsage(user_id=user.id),
        models.PlanApplication(user_id=user.id, card_id="card", workout_ids=[]),
        models.ChatMemory(user_id=user.id, key="k", value="v"),
        models.ExerciseRequest(type="exercise", exercise_name="x", requested_by_id=user.id,
                               exercise_id=exercise.id, muscle_id=muscle.id, status="approved"),
    ])
    db.commit()
    return user.id


def _rows_per_table(db, user_id):
    """How many rows of each table mention the user, in any column."""
    db.expire_all()
    counts = {}
    for table in models.Base.metadata.sorted_tables:
        owned = [c for c in table.columns if any(fk.column.table.name == "users" for fk in c.foreign_keys)]
        if table.name == "users":
            owned = [table.c.id]
        if table.name in ("exercise_sets", "fitbit_data"):
            workouts = select(models.Workout.id).where(models.Workout.user_id == user_id)
            counts[table.name] = db.scalar(select(func.count()).select_from(table).where(table.c.workout_id.in_(workouts)))
            continue
        matches = [c == user_id for c in table.columns if isinstance(c.type, String)]
        if owned:
            counts[table.name] = sum(
                db.scalar(select(func.count()).select_from(table).where(match)) for match in matches)
    return counts


def _user_tables():
    """Every table reached from ``users`` by a foreign key: a new one has to be seeded above."""
    reached = {"users"}
    for table in models.Base.metadata.sorted_tables:
        if any(fk.column.table.name in reached and fk.ondelete in ("CASCADE", "SET NULL") for fk in table.foreign_keys):
            if any(fk.column.table.name in {"users", "workouts"} for fk in table.foreign_keys):
                reached.add(table.name)
    return reached


def test_every_column_named_after_a_user_is_a_foreign_key():
    for table in models.Base.metadata.sorted_tables:
        for column in table.columns:
            if column.name in ("user_id", "requested_by_id", "reviewed_by_id"):
                assert [fk.column.table.name for fk in column.foreign_keys] == ["users"], f"{table.name}.{column.name}"


@pytest.fixture
def google():
    """Revocation, the health provider and Calendar deletion, all mocked."""
    with (
        patch("app.services.google_calendar.requests.post") as revoke,
        patch("app.health.google_health.GoogleHealthProvider.revoke") as health,
        patch("app.account.google_calendar.get_google_credentials", return_value=MagicMock()) as credentials,
        patch("app.account.google_calendar.delete_event", return_value=True) as delete_event,
    ):
        yield {"revoke": revoke, "health": health, "credentials": credentials, "delete_event": delete_event}


@pytest.mark.anyio
async def test_no_row_of_the_account_is_left_and_the_rest_stays(client, db, auth_headers, user_b_headers, google):
    mine, other = _seed(db, "user@test.com"), _seed(db, "user-b@test.com")
    db.query(models.ExerciseRequest).filter_by(requested_by_id=other).update({"reviewed_by_id": mine})
    db.commit()
    seeded = _rows_per_table(db, mine)
    assert set(seeded) == _user_tables() and all(seeded.values()), "seed every table of a user"
    others = _rows_per_table(db, other)
    catalog = (db.query(models.Exercise).count(), db.query(models.Muscle).count())

    resp = await client.request("DELETE", "/users/me", json=BODY, headers=auth_headers)

    assert resp.status_code == 200 and resp.json()["code"] == "ACCOUNT_DELETED"
    assert resp.json()["calendar_events"] == {"deleted": 0, "not_deleted": 0}
    assert not any(_rows_per_table(db, mine).values())
    assert _rows_per_table(db, other) == others
    assert (db.query(models.Exercise).count(), db.query(models.Muscle).count()) == catalog
    assert google["revoke"].call_args.kwargs["data"] == {"token": f"ref-{mine}"}
    google["health"].assert_called_once_with("health")
    google["delete_event"].assert_not_called()
    assert 'refresh_token=""' in resp.headers["set-cookie"]
    assert (await client.get("/auth/me", headers=auth_headers)).status_code == 401
    assert (await client.get("/auth/me", headers=user_b_headers)).status_code == 200


@pytest.mark.anyio
async def test_calendar_events_are_deleted_only_when_asked_and_only_our_own(client, db, auth_headers, google):
    mine = _seed(db, "user@test.com")

    resp = await client.request(
        "DELETE", "/users/me", json={**BODY, "delete_calendar_events": True}, headers=auth_headers)

    assert resp.json()["calendar_events"] == {"deleted": 1, "not_deleted": 0}
    assert [c.args[2] for c in google["delete_event"].call_args_list] == [f"ours-{mine}"]


@pytest.mark.anyio
async def test_events_are_not_reported_as_deleted_without_calendar_access(client, db, auth_headers, google):
    _seed(db, "user@test.com")
    google["credentials"].return_value = None

    resp = await client.request(
        "DELETE", "/users/me", json={**BODY, "delete_calendar_events": True}, headers=auth_headers)

    assert resp.json()["calendar_events"] == {"deleted": 0, "not_deleted": 1}


@pytest.mark.anyio
async def test_the_account_is_deleted_when_google_is_unreachable(client, db, auth_headers, google):
    mine = _seed(db, "user@test.com")
    google["revoke"].side_effect = OSError("down")
    google["health"].side_effect = OSError("down")
    google["credentials"].side_effect = OSError("down")

    resp = await client.request(
        "DELETE", "/users/me", json={**BODY, "delete_calendar_events": True}, headers=auth_headers)

    assert resp.status_code == 200 and resp.json()["calendar_events"] == {"deleted": 0, "not_deleted": 1}
    assert not any(_rows_per_table(db, mine).values())


@pytest.mark.anyio
@pytest.mark.parametrize("body", [None, {}, {"confirm": "delete"}, {"confirm": "DELETE", "delete_calendar_events": "x"}])
async def test_deleting_needs_an_explicit_confirmation(client, db, auth_headers, google, body):
    resp = await client.request("DELETE", "/users/me", json=body, headers=auth_headers)

    assert resp.status_code == 422
    assert db.query(models.User).count() == 1
    google["revoke"].assert_not_called()


@pytest.mark.anyio
async def test_deleting_requires_login(client):
    assert (await client.request("DELETE", "/users/me", json=BODY)).status_code == 401


@pytest.mark.anyio
async def test_events_created_by_gymhub_are_marked(client, db, auth_headers):
    user = db.query(models.User).one()
    db.add(models.UserTokens(user_id=user.id, google_access_token="acc", selected_calendar_id="cal"))
    db.commit()
    service = MagicMock()
    service.events.return_value.insert.return_value.execute.return_value = {"id": "new"}
    with patch("app.services.google_calendar.build", return_value=service):
        resp = await client.post("/workouts", json={
            "title": "Pecho", "start_time": START.isoformat(), "end_time": END.isoformat(), "exercise_sets": [],
        }, headers=auth_headers)

    assert resp.status_code == 200
    workout = db.query(models.Workout).one()
    assert (workout.google_event_id, workout.google_event_created) == ("new", True)
