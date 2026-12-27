"""The neck muscle group, and the one duplicate exercise the owner decided to merge."""
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import catalog, models
from app.migrate import upgrade_schema
from tests.test_migrations import new_database  # noqa: F401 - fixture


def test_the_neck_group_is_seeded_and_the_library_uses_it(db):
    catalog.seed_muscles(db)
    catalog.seed_muscles(db)

    neck = db.query(models.Muscle).filter_by(name="cuello").one()
    assert neck.slug == "neck"
    entries = list(catalog.FreeExerciseDbSource().entries())
    assert sum(e.primary_muscles == ("neck",) for e in entries) == 5
    assert not any(e.unmapped_muscles for e in entries)


def test_a_neck_muscle_that_already_exists_is_adopted_not_duplicated(db):
    db.add(models.Muscle(name="Cuello", slug="cuello"))
    db.commit()

    catalog.seed_muscles(db)

    assert [(m.name, m.slug) for m in db.query(models.Muscle) if m.name.lower() == "cuello"] == [("Cuello", "neck")]


@pytest.fixture
def engine(new_database):  # noqa: F811 - SQLite, and PostgreSQL when configured
    engine = new_database()
    with engine.connect() as conn:
        upgrade_schema(conn, "0009")
    return engine


def _two_kickbacks(db, with_set=False):
    glutes = models.Muscle(name="gluteos")
    user = models.User(email="a@test.com", name="A")
    db.add_all([glutes, user])
    db.flush()
    old = models.Exercise(name="Patada de gluteos", muscle_id=glutes.id)
    library = models.Exercise(name="Glute Kickback", muscle_id=glutes.id, source="free-exercise-db",
                              source_id="Glute_Kickback")
    db.add_all([old, library])
    db.flush()
    db.add(models.ExerciseRequest(type="exercise", exercise_name="x", requested_by_id=user.id,
                                  exercise_id=old.id, status="approved"))
    if with_set:
        workout = models.Workout(user_id=user.id, title="Legs", start_time=models.clock.utcnow(),
                                 end_time=models.clock.utcnow())
        workout.exercise_sets = [models.ExerciseSet(exercise_id=old.id, value="1", measurement="kg")]
        db.add(workout)
    db.commit()
    return old.id, library.id


def _upgrade(engine):
    with engine.connect() as conn:
        upgrade_schema(conn)


def test_the_duplicate_is_folded_into_the_library_exercise(engine):
    with Session(engine) as db:
        old, library = _two_kickbacks(db)

    _upgrade(engine)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM alembic_version"))
        conn.execute(text("INSERT INTO alembic_version VALUES ('0009')"))
    _upgrade(engine)  # a second run changes nothing

    with Session(engine) as db:
        assert db.get(models.Exercise, old) is None
        assert catalog.resolve_exercise(db, "Patada de gluteos", locale="es").match.id == library
        assert db.query(models.ExerciseRequest).one().exercise_id == library


def test_a_duplicate_with_sets_is_left_as_it_is(engine):
    with Session(engine) as db:
        old, library = _two_kickbacks(db, with_set=True)

    _upgrade(engine)

    with Session(engine) as db:
        assert {old, library} <= {e.id for e in db.query(models.Exercise)}  # both are still there
        assert db.query(models.ExerciseSet).one().exercise_id == old
