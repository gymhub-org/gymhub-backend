"""``external_ids`` of ``POST /workouts/sync-health-create-missing``: the user chooses what gets created."""
from datetime import timedelta

import pytest

from app import clock, models
from health_fakes import patch_provider

URL = "/workouts/sync-health-create-missing"


def _run(log_id, days_ago=3):
    start = clock.utcnow() - timedelta(days=days_ago)
    return {"logId": log_id, "activityName": "Run", "startTime": f"{start:%Y-%m-%dT%H:%M:%S}Z",
            "duration": 1_800_000, "distance": 5.0, "calories": 300}


def _connect(db, email="user@test.com"):
    user = db.query(models.User).filter(models.User.email == email).one()
    db.add(models.UserTokens(user_id=user.id, fitbit_access_token="a", fitbit_refresh_token="r"))
    db.commit()
    return user


@pytest.fixture
def activities(db, auth_headers):
    """Three pending runs, far enough apart not to overlap each other."""
    _connect(db)
    with patch_provider("list_activities", return_value=[_run("1", 3), _run("2", 4), _run("3", 5)]):
        yield


def _created(db):
    db.expire_all()
    return sorted(row.provider_log_id for row in db.query(models.HealthData))


@pytest.mark.anyio
async def test_the_listed_log_ids_create_exactly_those_activities(client, db, auth_headers, activities):
    listed = await client.get("/workouts/health-pending", headers=auth_headers)
    chosen = [item["log_id"] for item in listed.json() if item["log_id"] != "2"]

    resp = await client.post(URL, json={"external_ids": chosen}, headers=auth_headers)

    assert resp.status_code == 200 and (resp.json()["created"], resp.json()["skipped_ids"]) == (2, [])
    assert _created(db) == ["1", "3"]
    left = await client.get("/workouts/health-pending", headers=auth_headers)
    assert [item["log_id"] for item in left.json()] == ["2"]


@pytest.mark.anyio
@pytest.mark.parametrize("body", [None, {}, {"external_ids": None}])
async def test_without_the_field_every_pending_activity_is_created(client, db, auth_headers, activities, body):
    resp = await client.post(URL, json=body, headers=auth_headers)

    assert resp.json()["created"] == 3 and resp.json()["skipped_ids"] == []


@pytest.mark.anyio
async def test_an_empty_list_creates_nothing(client, db, auth_headers, activities):
    resp = await client.post(URL, json={"external_ids": []}, headers=auth_headers)

    assert resp.status_code == 200 and resp.json()["created"] == 0 and _created(db) == []


@pytest.mark.anyio
async def test_unknown_and_no_longer_pending_ids_are_skipped(client, db, auth_headers, activities):
    body = {"external_ids": ["1", "nope"]}
    first = await client.post(URL, json=body, headers=auth_headers)
    again = await client.post(URL, json=body, headers=auth_headers)

    assert (first.json()["created"], first.json()["skipped_ids"]) == (1, ["nope"])
    assert (again.status_code, again.json()["created"], again.json()["skipped_ids"]) == (200, 0, ["1", "nope"])
    assert _created(db) == ["1"]


@pytest.mark.anyio
async def test_only_the_callers_pending_activities_can_be_created(client, db, auth_headers):
    _connect(db)
    other = models.User(email="other@test.com", name="Other")
    db.add(other)
    db.commit()
    theirs = models.Workout(user_id=other.id, title="Run", start_time=clock.utcnow(), end_time=clock.utcnow())
    theirs.health_data = models.HealthData(provider_log_id="theirs", activity_name="Run")
    db.add(theirs)
    db.commit()

    with patch_provider("list_activities", return_value=[_run("mine")]):
        resp = await client.post(URL, json={"external_ids": ["theirs", "mine"]}, headers=auth_headers)

    assert (resp.json()["created"], resp.json()["skipped_ids"]) == (1, ["theirs"])
    assert db.query(models.Workout).filter(models.Workout.user_id == other.id).count() == 1


@pytest.mark.anyio
@pytest.mark.parametrize(("query", "days"), [("", 30), ("?days=60", 60)])
async def test_a_chosen_id_is_looked_for_in_the_window_that_listed_it(client, db, auth_headers, query, days):
    """A newer stored activity narrows the default window of a full run; it must not hide a chosen id."""
    user = _connect(db)
    newer = models.Workout(user_id=user.id, title="Run", start_time=clock.utcnow() - timedelta(hours=2),
                           end_time=clock.utcnow() - timedelta(hours=1))
    newer.health_data = models.HealthData(provider_log_id="newer", activity_name="Run")
    db.add(newer)
    db.commit()

    with patch_provider("list_activities", return_value=[]) as listing:
        await client.post(URL + query, json={"external_ids": ["old"]}, headers=auth_headers)

    asked_from = listing.call_args.kwargs["after"]
    assert abs(clock.utcnow() - timedelta(days=days) - asked_from) < timedelta(minutes=1)


@pytest.mark.anyio
async def test_without_a_connected_provider_the_chosen_ids_are_skipped(client, auth_headers):
    resp = await client.post(URL, json={"external_ids": ["1"]}, headers=auth_headers)

    assert (resp.json()["outcome"], resp.json()["skipped_ids"]) == ("skipped", ["1"])


@pytest.mark.anyio
@pytest.mark.parametrize("body", [
    {"external_ids": "1"},
    {"external_ids": [1]},
    {"external_ids": [""]},
    {"external_ids": ["x" * 201]},
    {"external_ids": [str(n) for n in range(201)]},
    {"external_id": ["1"]},  # a misspelled field must not mean "create everything"
])
async def test_an_invalid_body_creates_nothing(client, db, auth_headers, activities, body):
    resp = await client.post(URL, json=body, headers=auth_headers)

    assert resp.status_code == 422 and _created(db) == []


@pytest.mark.anyio
async def test_a_selection_needs_a_session_and_the_health_consent(client, db, auth_headers, activities):
    assert (await client.post(URL, json={"external_ids": ["1"]})).status_code == 401

    await client.delete("/users/me/consents/health_sync", headers=auth_headers)
    resp = await client.post(URL, json={"external_ids": ["1"]}, headers=auth_headers)

    assert resp.status_code == 403 and _created(db) == []
