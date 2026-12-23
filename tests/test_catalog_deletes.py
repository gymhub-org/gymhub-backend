"""Root catalog deletes and their effect on other users' data (audit C2).

`DELETE /exercises/{id}` and `DELETE /muscles/{id}` are documented to cascade to every
user's sets; those tests pin that behavior. `POST /exercises/reset-all` must leave the
database consistent for the users it does not own (no orphan sets, workouts still load).
"""
from datetime import datetime

import pytest

from app import auth, models


def _make_user(db, email):
    user = models.User(email=email, name=email.split("@")[0])
    db.add(user)
    db.commit()
    return user


def _headers(user):
    token = auth.create_access_token(data={"sub": user.email})
    return {"Authorization": f"Bearer {token}"}


def _catalog(db):
    chest = models.Muscle(name="pecho")
    back = models.Muscle(name="espalda")
    db.add_all([chest, back])
    db.flush()
    bench = models.Exercise(name="press banca", muscle_id=chest.id)
    row = models.Exercise(name="remo", muscle_id=back.id)
    db.add_all([bench, row])
    db.commit()
    return chest, back, bench, row


def _workout_with_sets(db, user, exercises):
    workout = models.Workout(
        user_id=user.id,
        title="Session",
        start_time=datetime(2026, 6, 1, 10, 0),
        end_time=datetime(2026, 6, 1, 11, 0),
    )
    db.add(workout)
    db.flush()
    for exercise in exercises:
        db.add(
            models.ExerciseSet(
                workout_id=workout.id,
                exercise_id=exercise.id,
                value="50",
                measurement="kg",
            )
        )
    db.commit()
    return workout


def _set_exercise_names(db, workout_id):
    db.expire_all()
    rows = (
        db.query(models.Exercise.name)
        .join(models.ExerciseSet, models.ExerciseSet.exercise_id == models.Exercise.id)
        .filter(models.ExerciseSet.workout_id == workout_id)
        .all()
    )
    return sorted(r[0] for r in rows)


async def _workouts_of(client, user):
    resp = await client.get("/workouts", headers=_headers(user))
    assert resp.status_code == 200
    return resp.json()


# ---------------------------------------------------------------------------
# DELETE /exercises/{id}: documented cascade to every user's sets (pinned)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_delete_exercise_removes_other_users_sets_of_that_exercise_only(
    client, root_headers, db
):
    _, _, bench, row = _catalog(db)
    other = _make_user(db, "other@test.com")
    workout = _workout_with_sets(db, other, [bench, row])

    resp = await client.delete(f"/exercises/{bench.id}", headers=root_headers)

    assert resp.status_code == 200
    assert _set_exercise_names(db, workout.id) == ["remo"]
    workouts = await _workouts_of(client, other)
    assert [w["id"] for w in workouts] == [workout.id]
    assert [s["exercise"]["name"] for s in workouts[0]["exercise_sets"]] == ["remo"]


@pytest.mark.anyio
async def test_delete_exercise_twice_is_404_the_second_time(client, root_headers, db):
    _, _, bench, _ = _catalog(db)

    first = await client.delete(f"/exercises/{bench.id}", headers=root_headers)
    second = await client.delete(f"/exercises/{bench.id}", headers=root_headers)

    assert (first.status_code, second.status_code) == (200, 404)


# ---------------------------------------------------------------------------
# DELETE /muscles/{id}: documented cascade through its exercises (pinned)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_delete_muscle_removes_other_users_sets_of_its_exercises_only(
    client, root_headers, db
):
    chest, _, bench, row = _catalog(db)
    other = _make_user(db, "other@test.com")
    workout = _workout_with_sets(db, other, [bench, row])

    resp = await client.delete(f"/muscles/{chest.id}", headers=root_headers)

    assert resp.status_code == 200
    assert db.query(models.Exercise).filter(models.Exercise.id == bench.id).first() is None
    assert _set_exercise_names(db, workout.id) == ["remo"]
    workouts = await _workouts_of(client, other)
    assert [s["exercise"]["name"] for s in workouts[0]["exercise_sets"]] == ["remo"]


# ---------------------------------------------------------------------------
# POST /exercises/reset-all: must not leave other users' data inconsistent
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_reset_all_leaves_no_orphan_sets_of_other_users(client, root_headers, db):
    _, _, bench, row = _catalog(db)
    other = _make_user(db, "other@test.com")
    workout = _workout_with_sets(db, other, [bench, row])

    resp = await client.post("/exercises/reset-all", headers=root_headers)

    assert resp.status_code == 200
    db.expire_all()
    assert db.query(models.Exercise).count() == 0
    assert db.query(models.Muscle).count() == 0
    assert db.query(models.ExerciseSet).count() == 0, "sets pointing at deleted exercises"
    assert db.query(models.Workout).filter(models.Workout.id == workout.id).count() == 1


@pytest.mark.anyio
async def test_reset_all_keeps_other_users_workouts_loadable(client, root_headers, db):
    _, _, bench, row = _catalog(db)
    other = _make_user(db, "other@test.com")
    workout = _workout_with_sets(db, other, [bench, row])

    await client.post("/exercises/reset-all", headers=root_headers)

    workouts = await _workouts_of(client, other)
    assert [w["id"] for w in workouts] == [workout.id]
    assert workouts[0]["exercise_sets"] == []


@pytest.mark.anyio
async def test_reset_all_wipes_only_the_root_users_workouts(client, root_headers, db):
    _, _, bench, _ = _catalog(db)
    root = db.query(models.User).filter(models.User.email == "root@test.com").one()
    other = _make_user(db, "other@test.com")
    root_workout_id = _workout_with_sets(db, root, [bench]).id
    other_workout_id = _workout_with_sets(db, other, [bench]).id

    await client.post("/exercises/reset-all", headers=root_headers)

    db.expire_all()
    remaining = {w.id for w in db.query(models.Workout).all()}
    assert remaining == {other_workout_id}
    assert root_workout_id not in remaining


@pytest.mark.anyio
async def test_reset_all_detaches_exercise_requests_from_the_wiped_catalog(
    client, root_headers, db
):
    chest, _, bench, _ = _catalog(db)
    other = _make_user(db, "other@test.com")
    request = models.ExerciseRequest(
        requested_by_id=other.id,
        type="exercise",
        exercise_name="press banca",
        muscle_name="pecho",
        muscle_id=chest.id,
        exercise_id=bench.id,
        status="approved",
    )
    db.add(request)
    db.commit()

    await client.post("/exercises/reset-all", headers=root_headers)

    db.expire_all()
    stored = db.query(models.ExerciseRequest).one()
    assert (stored.muscle_id, stored.exercise_id) == (None, None)
