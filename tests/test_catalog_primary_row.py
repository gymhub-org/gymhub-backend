"""Every exercise has one ``primary`` ``exercise_muscles`` row for its muscle, kept in step (spec 2.1)."""
import pytest

from app import catalog, models
from app.catalog.models import ExerciseMuscle

pytestmark = pytest.mark.anyio


@pytest.fixture
def muscles(db):
    chest, back = models.Muscle(name="pecho"), models.Muscle(name="espalda")
    db.add_all([chest, back])
    db.commit()
    return chest, back


def rows(db, exercise):
    return sorted((r.muscle_id, r.role) for r in db.query(ExerciseMuscle).filter_by(exercise_id=exercise.id))


def test_a_new_exercise_gets_its_primary_row(db, muscles):
    chest, _ = muscles
    exercise = models.Exercise(name="press", muscle_id=chest.id)
    db.add(exercise)
    db.commit()
    assert rows(db, exercise) == [(chest.id, "primary")]


def test_a_pending_exercise_made_by_a_sync_gets_it_too(db, muscles):
    chest, _ = muscles
    pending = catalog.get_or_create_pending(db, "Mi invento", chest.id)
    db.commit()
    assert rows(db, pending) == [(chest.id, "primary")]


async def test_an_exercise_created_by_the_api_gets_it(client, root_headers, db, muscles):
    chest, _ = muscles
    resp = await client.post("/exercises", json={"name": "Nuevo", "muscle_id": chest.id}, headers=root_headers)
    assert resp.status_code == 200
    exercise = db.get(models.Exercise, resp.json()["id"])
    assert rows(db, exercise) == [(chest.id, "primary")]


async def test_moving_an_exercise_to_another_muscle_moves_its_primary_row(client, root_headers, db, muscles):
    chest, back = muscles
    exercise = models.Exercise(name="remo", muscle_id=chest.id)
    db.add(exercise)
    db.commit()
    resp = await client.put(f"/exercises/{exercise.id}", json={"name": "remo", "muscle_id": back.id}, headers=root_headers)
    assert resp.status_code == 200
    db.expire_all()
    assert rows(db, exercise) == [(back.id, "primary")]


def test_a_move_keeps_the_other_muscle_rows_and_promotes_an_existing_secondary(db, muscles):
    chest, back = muscles
    exercise = models.Exercise(name="pullover", muscle_id=chest.id)
    db.add(exercise)
    db.commit()
    db.add(ExerciseMuscle(exercise_id=exercise.id, muscle_id=back.id, role="secondary"))
    db.commit()
    exercise.muscle_id = back.id
    db.commit()
    assert rows(db, exercise) == [(back.id, "primary")]
    third = models.Muscle(name="triceps")
    db.add(third)
    db.commit()
    db.add(ExerciseMuscle(exercise_id=exercise.id, muscle_id=third.id, role="secondary"))
    db.commit()
    exercise.muscle_id = chest.id
    db.commit()
    assert rows(db, exercise) == sorted([(chest.id, "primary"), (third.id, "secondary")])


def test_renaming_without_a_move_changes_no_row(db, muscles):
    chest, _ = muscles
    exercise = models.Exercise(name="a", muscle_id=chest.id)
    db.add(exercise)
    db.commit()
    exercise.name = "b"
    db.commit()
    assert rows(db, exercise) == [(chest.id, "primary")]
