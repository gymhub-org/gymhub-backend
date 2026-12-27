"""Root catalog deletes and their effect on other users' data (audit C2).

`DELETE /exercises/{id}` and `DELETE /muscles/{id}` answer 409 while any set (of any
user) references the item. No route wipes them: `POST /exercises/reset-all` was removed.
"""
from datetime import datetime

import pytest

from app import auth, models
from app.main import app


def _make_user(db, email):
    user = models.User(email=email, name=email.split("@")[0])
    db.add(user)
    db.commit()
    return user


def _headers(user):
    token = auth.create_access_token(data={"sub": user.id})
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
# DELETE /exercises/{id} and /muscles/{id}: refused (409) while any set uses them
# ---------------------------------------------------------------------------


def _exists(db, model, item_id):
    db.expire_all()
    return db.query(model).filter(model.id == item_id).first() is not None


@pytest.mark.anyio
async def test_delete_exercise_used_by_another_user_is_409_and_deletes_nothing(
    client, root_headers, db
):
    _, _, bench, row = _catalog(db)
    other = _make_user(db, "other@test.com")
    second = _make_user(db, "second@test.com")
    workout = _workout_with_sets(db, other, [bench, bench, row])
    _workout_with_sets(db, second, [bench])

    resp = await client.delete(f"/exercises/{bench.id}", headers=root_headers)

    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "3 set(s)" in detail and "2 user(s)" in detail
    assert _exists(db, models.Exercise, bench.id)
    assert _set_exercise_names(db, workout.id) == ["press banca", "press banca", "remo"]
    workouts = await _workouts_of(client, other)
    assert len(workouts[0]["exercise_sets"]) == 3


@pytest.mark.anyio
async def test_delete_exercise_used_only_by_root_is_409(client, root_headers, db):
    _, _, bench, _ = _catalog(db)
    root = db.query(models.User).filter(models.User.email == "root@test.com").one()
    _workout_with_sets(db, root, [bench])

    resp = await client.delete(f"/exercises/{bench.id}", headers=root_headers)

    assert resp.status_code == 409
    assert "1 set(s)" in resp.json()["detail"] and "1 user(s)" in resp.json()["detail"]
    assert _exists(db, models.Exercise, bench.id)


@pytest.mark.anyio
async def test_delete_unused_exercise_succeeds_and_reads_back_as_gone(
    client, root_headers, db
):
    _, _, bench, row = _catalog(db)
    other = _make_user(db, "other@test.com")
    _workout_with_sets(db, other, [row])  # another exercise is used, this one is not

    resp = await client.delete(f"/exercises/{bench.id}", headers=root_headers)

    assert resp.status_code == 200
    assert not _exists(db, models.Exercise, bench.id)
    assert _exists(db, models.Exercise, row.id)


@pytest.mark.anyio
async def test_delete_exercise_twice_is_404_the_second_time(client, root_headers, db):
    _, _, bench, _ = _catalog(db)

    first = await client.delete(f"/exercises/{bench.id}", headers=root_headers)
    second = await client.delete(f"/exercises/{bench.id}", headers=root_headers)

    assert (first.status_code, second.status_code) == (200, 404)


@pytest.mark.anyio
async def test_delete_muscle_with_used_exercise_is_409_and_deletes_nothing(
    client, root_headers, db
):
    chest, _, bench, row = _catalog(db)
    other = _make_user(db, "other@test.com")
    workout = _workout_with_sets(db, other, [bench, row])

    resp = await client.delete(f"/muscles/{chest.id}", headers=root_headers)

    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "1 set(s)" in detail and "1 user(s)" in detail
    assert _exists(db, models.Muscle, chest.id)
    assert _exists(db, models.Exercise, bench.id)
    assert _set_exercise_names(db, workout.id) == ["press banca", "remo"]


@pytest.mark.anyio
async def test_delete_muscle_used_by_root_is_409(client, root_headers, db):
    chest, _, bench, _ = _catalog(db)
    root = db.query(models.User).filter(models.User.email == "root@test.com").one()
    _workout_with_sets(db, root, [bench])

    resp = await client.delete(f"/muscles/{chest.id}", headers=root_headers)

    assert resp.status_code == 409
    assert _exists(db, models.Muscle, chest.id)


@pytest.mark.anyio
async def test_delete_unused_muscle_removes_it_and_its_exercises(client, root_headers, db):
    chest, back, bench, row = _catalog(db)
    other = _make_user(db, "other@test.com")
    _workout_with_sets(db, other, [row])  # only the other muscle is in use

    resp = await client.delete(f"/muscles/{chest.id}", headers=root_headers)

    assert resp.status_code == 200
    assert not _exists(db, models.Muscle, chest.id)
    assert not _exists(db, models.Exercise, bench.id)
    assert _exists(db, models.Muscle, back.id)


@pytest.mark.anyio
async def test_cleanup_unused_deletes_only_unused_pending_exercises(client, root_headers, db):
    _, _, bench, row = _catalog(db)
    bench.status = "pending"
    db.commit()
    other = _make_user(db, "other@test.com")
    _workout_with_sets(db, other, [row])

    resp = await client.post("/exercises/cleanup-unused?dry_run=false", headers=root_headers)

    assert resp.status_code == 200
    assert not _exists(db, models.Exercise, bench.id)
    assert _exists(db, models.Exercise, row.id)


@pytest.mark.anyio
async def test_there_is_no_route_that_wipes_the_catalog(client, root_headers, db):
    _, _, bench, _ = _catalog(db)
    _workout_with_sets(db, _make_user(db, "other@test.com"), [bench])

    resp = await client.post("/exercises/reset-all", headers=root_headers)

    assert resp.status_code in (404, 405)  # the path now only matches GET /exercises/{id}
    assert "/exercises/reset-all" not in app.openapi()["paths"]
    assert db.query(models.ExerciseSet).count() == 1
