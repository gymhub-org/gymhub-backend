"""Phase 3c: ON DELETE RESTRICT between muscles, exercises and sets (catalog spec 2.6)."""
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import models
from app.catalog import migrations
from app.database import Base

pytestmark = pytest.mark.anyio


@pytest.fixture
def fk_db(db):
    """The test database with SQLite enforcing foreign keys (it does not by default)."""
    db.connection().exec_driver_sql("PRAGMA foreign_keys=ON")
    yield db
    db.rollback()
    db.connection().exec_driver_sql("PRAGMA foreign_keys=OFF")


@pytest.fixture
def world(fk_db):
    user = models.User(email="u@t.com", name="U")
    muscle = models.Muscle(name="pecho")
    fk_db.add_all([user, muscle])
    fk_db.flush()
    exercise = models.Exercise(name="press banca", muscle_id=muscle.id)
    empty = models.Exercise(name="sin sets", muscle_id=muscle.id)
    fk_db.add_all([exercise, empty])
    workout = models.Workout(user_id=user.id, title="W", start_time=datetime(2026, 6, 1, 10), end_time=datetime(2026, 6, 1, 11))
    fk_db.add(workout)
    fk_db.flush()
    fk_db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=exercise.id, value="80", measurement="kg"))
    fk_db.commit()
    return type("W", (), {"db": fk_db, "user": user, "muscle": muscle, "exercise": exercise, "empty": empty, "workout": workout})


def _count(db, table):
    return db.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()


# ---- the declared rules ---------------------------------------------------------------------------------

def _rule(table, column):
    (fk,) = [f for f in Base.metadata.tables[table].c[column].foreign_keys]
    return fk.ondelete


def test_the_catalog_foreign_keys_restrict_and_the_user_data_ones_still_cascade():
    assert _rule("exercises", "muscle_id") == "RESTRICT"
    assert _rule("exercise_sets", "exercise_id") == "RESTRICT"
    assert _rule("exercise_sets", "workout_id") == "CASCADE"
    assert _rule("workouts", "user_id") == "CASCADE"


def test_the_orm_no_longer_cascades_the_deletion_of_an_exercise_to_its_sets():
    assert "delete" not in models.Exercise.sets.property.cascade


# ---- enforced by the database -----------------------------------------------------------------------------

def test_deleting_an_exercise_that_has_sets_fails_in_the_database(world):
    with pytest.raises(IntegrityError):
        world.db.execute(text("DELETE FROM exercises WHERE id = :i"), {"i": world.exercise.id})
    world.db.rollback()
    assert _count(world.db, "exercise_sets") == 1


def test_deleting_an_exercise_through_the_orm_does_not_remove_its_sets(world):
    world.db.delete(world.exercise)
    with pytest.raises(IntegrityError):
        world.db.commit()
    world.db.rollback()
    assert _count(world.db, "exercise_sets") == 1 and _count(world.db, "exercises") == 2


def test_deleting_a_muscle_whose_exercises_have_sets_fails_in_the_database(world):
    with pytest.raises(IntegrityError):
        world.db.execute(text("DELETE FROM muscles WHERE id = :i"), {"i": world.muscle.id})
    world.db.rollback()
    world.db.delete(world.muscle)
    with pytest.raises(IntegrityError):
        world.db.commit()
    world.db.rollback()
    assert _count(world.db, "exercise_sets") == 1 and _count(world.db, "muscles") == 1


def test_an_exercise_without_sets_and_an_empty_muscle_can_still_be_deleted(world):
    world.db.delete(world.empty)
    world.db.commit()
    other = models.Muscle(name="solo")
    world.db.add(other)
    world.db.flush()
    world.db.add(models.Exercise(name="otro", muscle_id=other.id))
    world.db.commit()
    world.db.delete(other)  # the ORM removes the muscle's own exercises first
    world.db.commit()
    assert world.db.query(models.Muscle).count() == 1


def test_deleting_a_workout_or_a_user_still_removes_their_sets(world):
    world.db.delete(world.workout)
    world.db.commit()
    assert _count(world.db, "exercise_sets") == 0
    workout = models.Workout(user_id=world.user.id, title="W2", start_time=datetime(2026, 6, 2, 10), end_time=datetime(2026, 6, 2, 11))
    world.db.add(workout)
    world.db.flush()
    world.db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=world.exercise.id, value="70", measurement="kg"))
    world.db.commit()
    world.db.delete(world.user)
    world.db.commit()
    assert _count(world.db, "exercise_sets") == 0 and _count(world.db, "workouts") == 0
    assert world.db.query(models.Exercise).count() == 2  # the catalog survives


def test_catalog_merge_still_deletes_the_merged_exercises_after_moving_their_sets(world):
    from app import catalog

    catalog.merge(world.db, [world.exercise.id], world.empty.id)
    world.db.commit()
    assert _count(world.db, "exercises") == 1 and _count(world.db, "exercise_sets") == 1


# ---- the API --------------------------------------------------------------------------------------------------

async def test_the_api_still_answers_409_before_the_database_is_asked(client, root_headers, world):
    assert (await client.delete(f"/exercises/{world.exercise.id}", headers=root_headers)).status_code == 409
    assert (await client.delete(f"/muscles/{world.muscle.id}", headers=root_headers)).status_code == 409
    assert _count(world.db, "exercise_sets") == 1


async def test_reset_all_still_wipes_everything_with_foreign_keys_enforced(client, root_headers, world):
    resp = await client.post("/exercises/reset-all", headers=root_headers)
    assert resp.status_code == 200
    assert (_count(world.db, "exercise_sets"), _count(world.db, "exercises"), _count(world.db, "muscles")) == (0, 0, 0)


# ---- the PostgreSQL migration -------------------------------------------------------------------------------

class FakePg:
    """Records the SQL of ``_restrict_catalog_foreign_keys`` and answers the constraint lookup."""

    def __init__(self, rules, dialect="postgresql"):
        self.dialect = MagicMock()
        self.dialect.name = dialect
        self.rules = rules  # {(table, column): (constraint name, confdeltype)}
        self.sql = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.sql.append(sql)
        result = MagicMock()
        if "pg_constraint" in sql:
            row = self.rules.get((params["table"], params["column"]))
            result.first.return_value = row
        return result

    def commit(self):
        self.sql.append("COMMIT")

    def ddl(self):
        return [s for s in self.sql if s.startswith("ALTER TABLE")]


LEGACY = {("exercises", "muscle_id"): ("exercises_muscle_id_fkey", "c"), ("exercise_sets", "exercise_id"): ("exercise_sets_exercise_id_fkey", "c")}


def test_the_migration_replaces_the_two_cascading_constraints_keeping_their_real_names():
    conn = FakePg(dict(LEGACY))
    migrations._restrict_catalog_foreign_keys(conn)
    ddl = conn.ddl()
    assert len(ddl) == 2
    assert 'ALTER TABLE exercises DROP CONSTRAINT "exercises_muscle_id_fkey", ADD CONSTRAINT "exercises_muscle_id_fkey" FOREIGN KEY (muscle_id) REFERENCES muscles (id) ON DELETE RESTRICT' in ddl
    assert 'ALTER TABLE exercise_sets DROP CONSTRAINT "exercise_sets_exercise_id_fkey", ADD CONSTRAINT "exercise_sets_exercise_id_fkey" FOREIGN KEY (exercise_id) REFERENCES exercises (id) ON DELETE RESTRICT' in ddl


def test_the_migration_leaves_constraints_that_already_restrict_and_runs_twice_safely():
    done = {k: (name, "r") for k, (name, _) in LEGACY.items()}
    conn = FakePg(done)
    migrations._restrict_catalog_foreign_keys(conn)
    assert conn.ddl() == []


def test_the_migration_skips_a_missing_constraint_and_other_databases(fk_db):
    conn = FakePg({})
    migrations._restrict_catalog_foreign_keys(conn)
    assert conn.ddl() == []
    other = FakePg(dict(LEGACY), dialect="sqlite")
    migrations._restrict_catalog_foreign_keys(other)
    assert other.sql == []
