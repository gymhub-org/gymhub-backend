"""The workout use cases, called directly (the route tests cover HTTP and the Calendar calls)."""
from datetime import datetime

import pytest

from app import models, schemas
from app.workouts import WorkoutRequestError, build_set_rows, create_workout, find_workout, list_workouts, replace_workout

START, END = datetime(2026, 5, 1, 10), datetime(2026, 5, 1, 11)


@pytest.fixture
def user(db):
    u = models.User(email="svc@test.com", name="Svc")
    db.add(u)
    db.commit()
    return u


def payload(cls, exercise_id, **kw):
    return cls(
        title="Pecho", start_time=START, end_time=END,
        exercise_sets=[schemas.ExerciseSetCreate(exercise_id=exercise_id, reps=5, weight_kg=60, is_completed=True, **kw)],
    )


def test_an_unknown_exercise_is_a_404(db):
    sets = [schemas.ExerciseSetCreate(exercise_id="nope", reps=5, weight_kg=60)]
    with pytest.raises(WorkoutRequestError) as err:
        build_set_rows(db, sets)
    assert (err.value.status_code, err.value.detail) == (404, "Exercise not found: nope")


def test_a_set_that_does_not_fit_its_exercise_is_a_422_naming_the_set(db, sample_exercise):
    sample_exercise.tracking_type = "weight_reps"
    db.commit()
    sets = [schemas.ExerciseSetCreate(exercise_id=sample_exercise.id, reps=5, weight_kg=60), schemas.ExerciseSetCreate(exercise_id=sample_exercise.id, duration_s=30)]
    with pytest.raises(WorkoutRequestError) as err:
        build_set_rows(db, sets)
    assert err.value.status_code == 422 and err.value.detail.startswith("Set 2:")


def test_set_numbers_count_from_one_per_exercise(db, sample_exercise):
    s = schemas.ExerciseSetCreate(exercise_id=sample_exercise.id, reps=5, weight_kg=60)
    assert [r["set_number"] for r in build_set_rows(db, [s, s, s])] == [1, 2, 3]


def test_create_stores_the_workout_and_its_sets(db, user, sample_exercise):
    w = create_workout(db, user.id, payload(schemas.WorkoutCreate, sample_exercise.id))
    assert w.user_id == user.id and len(w.exercise_sets) == 1


def test_find_is_scoped_to_the_user(db, user, sample_exercise):
    w = create_workout(db, user.id, payload(schemas.WorkoutCreate, sample_exercise.id))
    assert find_workout(db, user.id, w.id).id == w.id
    with pytest.raises(WorkoutRequestError) as err:
        find_workout(db, "someone-else", w.id)
    assert err.value.status_code == 404


def test_list_filters_by_date_and_orders_newest_first(db, user, sample_exercise):
    a = create_workout(db, user.id, payload(schemas.WorkoutCreate, sample_exercise.id))
    b = schemas.WorkoutCreate(title="b", start_time=datetime(2026, 6, 1, 10), end_time=datetime(2026, 6, 1, 11), exercise_sets=[])
    later = create_workout(db, user.id, b)
    assert [w.id for w in list_workouts(db, user.id)] == [later.id, a.id]
    assert [w.id for w in list_workouts(db, user.id, start_date=datetime(2026, 5, 15))] == [later.id]


def test_a_rejected_replace_leaves_the_stored_sets(db, user, sample_exercise):
    w = create_workout(db, user.id, payload(schemas.WorkoutCreate, sample_exercise.id))
    bad = schemas.WorkoutUpdate(title="x", start_time=START, end_time=END, exercise_sets=[schemas.ExerciseSetCreate(exercise_id="nope", reps=1, weight_kg=1)])
    with pytest.raises(WorkoutRequestError):
        replace_workout(db, w, bad, None)
    db.rollback()
    assert db.query(models.ExerciseSet).filter_by(workout_id=w.id).count() == 1
    assert db.get(models.Workout, w.id).title == "Pecho"


def test_replace_overwrites_title_and_sets(db, user, sample_exercise):
    w = create_workout(db, user.id, payload(schemas.WorkoutCreate, sample_exercise.id))
    new = schemas.WorkoutUpdate(title="Nuevo", start_time=START, end_time=END, exercise_sets=[])
    replace_workout(db, w, new, None)
    db.commit()
    assert db.get(models.Workout, w.id).title == "Nuevo"
    assert db.query(models.ExerciseSet).filter_by(workout_id=w.id).count() == 0
