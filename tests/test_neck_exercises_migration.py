"""Revision 0012: the neck exercises reach databases whose library was imported without them."""
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import catalog, clock, models
from app.db_migrations import __file__ as migrations_package
from app.migrate import migrate, upgrade_schema
from tests.test_migrations import new_database  # noqa: F401  (fixture: SQLite and PostgreSQL)

NECK_IDS = {
    "Isometric_Neck_Exercise_-_Front_And_Back",
    "Isometric_Neck_Exercise_-_Sides",
    "Lying_Face_Down_Plate_Neck_Resistance",
    "Lying_Face_Up_Plate_Neck_Resistance",
    "Seated_Head_Harness_Neck_Resistance",
}


class _Library(catalog.FreeExerciseDbSource):
    """The vendored library, or a small part of it: enough to tell an imported database apart."""

    def __init__(self, ids):
        super().__init__()
        self.ids = ids

    def entries(self):
        return [e for e in super().entries() if e.source_id in self.ids]


def _others() -> set[str]:
    every = [e.source_id for e in catalog.FreeExerciseDbSource().entries()]
    return set(sorted(i for i in every if i not in NECK_IDS)[:6])


def _import(engine, ids):
    with Session(engine) as db:
        report = catalog.import_catalog(db, _Library(ids), dry_run=False)
    catalog.load_all_translations(lambda: Session(engine))
    return report


def _before_0012(engine, *, library=True):
    """A database as the previous release left it: schema at 0011, library imported without the neck."""
    with engine.connect() as conn:
        upgrade_schema(conn, "0011")
    with Session(engine) as db:
        catalog.seed_muscles(db)
    with engine.connect() as conn:
        catalog.apply_catalog_migrations(conn)
    if library:
        _import(engine, _others())


def _rows(engine, sql):
    with engine.connect() as conn:
        return sorted((tuple(row) for row in conn.execute(text(sql))), key=repr)


def _catalog(engine):
    """The whole catalog by its natural keys (ids differ between databases)."""
    return {
        "exercises": _rows(engine, "SELECT e.name, e.slug, m.slug, e.tracking_type, e.source, e.source_id, e.status, "
                                   "e.category, e.level, e.equipment, e.mechanic, e.force, e.video_url_1, e.image_url "
                                   "FROM exercises e JOIN muscles m ON m.id = e.muscle_id"),
        "names": _rows(engine, "SELECT e.slug, n.locale, n.name, n.normalized, n.kind FROM exercise_names n "
                               "JOIN exercises e ON e.id = n.exercise_id"),
        "muscles": _rows(engine, "SELECT e.slug, m.slug, x.role FROM exercise_muscles x "
                                 "JOIN exercises e ON e.id = x.exercise_id JOIN muscles m ON m.id = x.muscle_id"),
        "instructions": _rows(engine, "SELECT e.slug, i.locale, i.steps FROM exercise_instructions i "
                                      "JOIN exercises e ON e.id = i.exercise_id"),
        "groups": _rows(engine, "SELECT m.slug, m.name, n.locale, n.name, n.kind FROM muscles m "
                                "JOIN muscle_names n ON n.muscle_id = m.id"),
    }


def _neck(engine):
    return {r[0] for r in _rows(engine, "SELECT source_id FROM exercises WHERE source_id IS NOT NULL")} & NECK_IDS


def _downgrade(engine):
    config = Config()
    config.set_main_option("script_location", str(Path(migrations_package).parent))
    with engine.connect() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, "0011")
        conn.commit()


def test_an_upgraded_database_ends_with_the_catalog_of_a_new_one(new_database):  # noqa: F811
    new = new_database("new")
    migrate(new)
    _import(new, _others() | NECK_IDS)
    migrate(new)  # the next start of the service
    expected = _catalog(new)

    upgraded = new_database("upgraded")
    _before_0012(upgraded)
    migrate(upgraded)

    assert _neck(upgraded) == NECK_IDS
    assert _catalog(upgraded) == expected


def test_it_adds_only_the_neck_exercises_and_twice_changes_nothing(new_database):  # noqa: F811
    engine = new_database()
    _before_0012(engine)
    with Session(engine) as db:
        renamed = db.query(models.Exercise).filter(models.Exercise.source_id.isnot(None)).first()
        renamed.name = "My own name"
        user = models.User(email="u@test.com")
        db.add(user)
        db.flush()
        workout = models.Workout(user_id=user.id, title="t", start_time=clock.utcnow(), end_time=clock.utcnow())
        db.add(workout)
        db.flush()
        db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=renamed.id, value="10", measurement="reps"))
        db.commit()
    before = _catalog(engine)
    sets = _rows(engine, "SELECT * FROM exercise_sets")

    migrate(engine)
    after = _catalog(engine)
    for table, rows in before.items():
        assert not set(rows) - set(after[table]), f"{table} lost or changed rows"
    assert len(after["exercises"]) == len(before["exercises"]) + 5
    assert _rows(engine, "SELECT * FROM exercise_sets") == sets

    _downgrade(engine)
    migrate(engine)
    assert _catalog(engine) == after
    report = _import(engine, NECK_IDS)  # the script finds nothing left to do
    assert report.created == report.linked == report.updated == []
    assert _catalog(engine) == after


def test_a_database_without_the_library_gets_nothing(new_database):  # noqa: F811
    engine = new_database()
    _before_0012(engine, library=False)
    before = _rows(engine, "SELECT id, name FROM exercises")

    migrate(engine)

    assert _rows(engine, "SELECT id, name FROM exercises") == before


def test_an_exercise_a_user_already_has_under_that_name_is_left_alone(new_database):  # noqa: F811
    engine = new_database()
    _before_0012(engine)
    name = next(e.name for e in _Library({"Isometric_Neck_Exercise_-_Sides"}).entries())
    with Session(engine) as db:
        neck = db.query(models.Muscle).filter(models.Muscle.slug == "neck").one()
        db.add(models.Exercise(name=name.upper(), muscle_id=neck.id))
        db.commit()
    mine = _rows(engine, f"SELECT * FROM exercises WHERE name = '{name.upper()}'")

    migrate(engine)

    assert _neck(engine) == NECK_IDS - {"Isometric_Neck_Exercise_-_Sides"}
    assert _rows(engine, f"SELECT * FROM exercises WHERE name = '{name.upper()}'") == mine


def test_a_database_that_never_had_the_neck_group_gets_it(new_database):  # noqa: F811
    engine = new_database()
    _before_0012(engine)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM muscle_names WHERE muscle_id IN (SELECT id FROM muscles WHERE slug = 'neck')"))
        conn.execute(text("DELETE FROM muscles WHERE slug = 'neck'"))

    migrate(engine)

    assert _neck(engine) == NECK_IDS
    assert _rows(engine, "SELECT name FROM muscles WHERE slug = 'neck'") == [("cuello",)]


def test_downgrading_keeps_the_exercises_somebody_logged(new_database):  # noqa: F811
    engine = new_database()
    _before_0012(engine)
    migrate(engine)
    with Session(engine) as db:
        exercise = db.query(models.Exercise).filter(
            models.Exercise.source_id == "Seated_Head_Harness_Neck_Resistance").one()
        user = models.User(email="u@test.com")
        db.add(user)
        db.flush()
        workout = models.Workout(user_id=user.id, title="t", start_time=clock.utcnow(), end_time=clock.utcnow())
        db.add(workout)
        db.flush()
        db.add(models.ExerciseSet(workout_id=workout.id, exercise_id=exercise.id, value="10", measurement="reps"))
        db.commit()
    before = _catalog(engine), _rows(engine, "SELECT * FROM exercise_sets")

    _downgrade(engine)

    assert (_catalog(engine), _rows(engine, "SELECT * FROM exercise_sets")) == before
