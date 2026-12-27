"""Catalog migration (spec 3.0, PR 1b), run against the schema production has today.

The tables are created with raw DDL that mirrors the schema before the catalog (the ORM models
now carry the new columns, so ``create_all`` cannot build the old shape). Fixture rows are
inserted with raw SQL and the oracle is the stored state read back after each run.
"""
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.catalog import apply_catalog_migrations, ensure_catalog_schema

CURRENT_SCHEMA = [
    """CREATE TABLE users (
        id VARCHAR NOT NULL PRIMARY KEY, email VARCHAR NOT NULL UNIQUE, name VARCHAR,
        picture_url VARCHAR, is_root INTEGER, height_cm FLOAT)""",
    """CREATE TABLE muscles (id VARCHAR NOT NULL PRIMARY KEY, name VARCHAR NOT NULL UNIQUE)""",
    """CREATE TABLE exercises (
        id VARCHAR NOT NULL PRIMARY KEY, name VARCHAR NOT NULL UNIQUE,
        muscle_id VARCHAR NOT NULL REFERENCES muscles (id) ON DELETE CASCADE,
        video_url_1 VARCHAR, video_url_2 VARCHAR, image_url VARCHAR, media_fetched_at DATETIME)""",
    """CREATE TABLE workouts (
        id VARCHAR NOT NULL PRIMARY KEY,
        user_id VARCHAR NOT NULL REFERENCES users (id) ON DELETE CASCADE,
        start_time DATETIME NOT NULL, end_time DATETIME NOT NULL,
        google_event_id VARCHAR, title VARCHAR NOT NULL)""",
    """CREATE TABLE exercise_sets (
        id VARCHAR NOT NULL PRIMARY KEY,
        workout_id VARCHAR NOT NULL REFERENCES workouts (id) ON DELETE CASCADE,
        exercise_id VARCHAR NOT NULL REFERENCES exercises (id) ON DELETE CASCADE,
        value VARCHAR NOT NULL, measurement VARCHAR NOT NULL, is_completed BOOLEAN NOT NULL)""",
]

# (exercise name, legacy sets as (value, measurement)): the units are deliberately messy,
# the catalog migration must never read or change them.
EXERCISES = {
    "press banca": [("80", "kg"), ("82.5", "kg"), ("12", "rep")],
    "Press Banca": [],  # same slug as the one above: collision suffix
    "plancha": [("45", "s"), ("60", "seg")],
    "flexiones": [("12", "rep"), ("10", "reps"), ("8", "kg")],
    "dominadas": [("3", "series")],
    "sin series": [],
}


@pytest.fixture
def conn():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.connect() as connection:
        for ddl in CURRENT_SCHEMA:
            connection.execute(text(ddl))
        for uid, email in (("u1", "a@test.com"), ("u2", "b@test.com")):
            connection.execute(text("INSERT INTO users (id, email, is_root) VALUES (:i, :e, 0)"), {"i": uid, "e": email})
        for mid, name in (("m1", "pecho"), ("m2", "abdomen"), ("m3", "Movilidad")):
            connection.execute(text("INSERT INTO muscles (id, name) VALUES (:i, :n)"), {"i": mid, "n": name})
        connection.execute(
            text("INSERT INTO workouts (id, user_id, start_time, end_time, title) "
                 "VALUES ('w1', 'u1', '2026-05-01 10:00', '2026-05-01 11:00', 'W')")
        )
        n = 0
        for name, sets in EXERCISES.items():
            ex_id = f"e{len(name)}{name[:2]}"
            connection.execute(
                text("INSERT INTO exercises (id, name, muscle_id) VALUES (:i, :n, 'm1')"), {"i": ex_id, "n": name}
            )
            for value, unit in sets:
                n += 1
                connection.execute(
                    text("INSERT INTO exercise_sets (id, workout_id, exercise_id, value, measurement, is_completed) "
                         "VALUES (:i, 'w1', :e, :v, :m, 1)"),
                    {"i": f"s{n}", "e": ex_id, "v": value, "m": unit},
                )
        connection.commit()
        yield connection


def _rows(conn, sql):
    return [tuple(r) for r in conn.execute(text(sql)).fetchall()]


def _dump(conn, *tables):
    return {t: _rows(conn, f"SELECT * FROM {t} ORDER BY 1, 2") for t in tables}


def test_migration_gives_every_exercise_a_slug_and_a_spanish_name(conn):
    apply_catalog_migrations(conn)

    exercises = {r[0]: r for r in _rows(conn, "SELECT name, slug, source, status FROM exercises")}
    assert set(exercises) == set(EXERCISES) | {"cardio"}  # the migration guarantees the cardio exercise
    assert exercises["Press Banca"][1] == "press-banca"  # backfill walks names in order
    assert exercises["press banca"][1:] == ("press-banca-2", "legacy", "active")  # collision suffix
    assert len({r[1] for r in exercises.values()}) == len(exercises)  # slugs unique
    names = _rows(conn, "SELECT e.name, n.locale, n.name, n.kind FROM exercise_names n JOIN exercises e ON e.id = n.exercise_id")
    assert sorted(names) == sorted((n, "es", n, "name") for n in exercises)


def test_no_default_unit_is_introduced_and_cardio_is_guaranteed_once(conn):
    apply_catalog_migrations(conn)

    columns = {c["name"] for c in inspect(conn).get_columns("exercises")}
    assert "default_unit" not in columns  # the set model owns units (spec 2.5)
    assert _rows(conn, "SELECT COUNT(*) FROM exercises WHERE name = 'cardio'") == [(1,)]


def test_migration_gives_muscles_slugs_and_es_en_names_and_aliases(conn):
    apply_catalog_migrations(conn)

    slugs = dict(_rows(conn, "SELECT name, slug FROM muscles"))
    assert slugs == {"pecho": "chest", "abdomen": "abs", "Movilidad": "movilidad", "cardio": "cardio"}
    names = {(r[0], r[1], r[2], r[3]) for r in _rows(
        conn, "SELECT m.name, n.locale, n.name, n.kind FROM muscle_names n JOIN muscles m ON m.id = n.muscle_id")}
    assert ("pecho", "es", "pecho", "name") in names
    assert ("pecho", "en", "chest", "name") in names
    assert ("abdomen", "es", "abdominales", "alias") in names  # replaces the hardcoded alias map
    assert ("Movilidad", "es", "Movilidad", "name") in names
    assert not any(n[0] == "Movilidad" and n[1] == "en" for n in names)  # custom muscle: no English invented


def test_users_that_existed_get_es_and_users_created_later_stay_null(conn):
    apply_catalog_migrations(conn)
    assert _rows(conn, "SELECT locale FROM users ORDER BY id") == [("es",), ("es",)]

    conn.execute(text("INSERT INTO users (id, email, is_root) VALUES ('u3', 'c@test.com', 0)"))
    conn.commit()
    apply_catalog_migrations(conn)

    assert _rows(conn, "SELECT locale FROM users WHERE id = 'u3'") == [(None,)]


def test_running_twice_is_a_no_op(conn):
    apply_catalog_migrations(conn)
    first = _dump(conn, "users", "muscles", "exercises", "muscle_names", "exercise_names")

    apply_catalog_migrations(conn)

    assert _dump(conn, "users", "muscles", "exercises", "muscle_names", "exercise_names") == first


LEGACY_SET_COLUMNS = "id, workout_id, exercise_id, value, measurement, is_completed"


def test_exercise_sets_workouts_and_users_data_are_untouched(conn):
    """The legacy columns of every set never change (the set model only adds columns, 1d)."""
    before = _rows(conn, f"SELECT {LEGACY_SET_COLUMNS} FROM exercise_sets ORDER BY id")
    assert before
    workouts_before = _dump(conn, "workouts")
    users_before = _rows(conn, "SELECT id, email, name, picture_url, is_root, height_cm FROM users ORDER BY id")

    apply_catalog_migrations(conn)
    apply_catalog_migrations(conn)

    assert _rows(conn, f"SELECT {LEGACY_SET_COLUMNS} FROM exercise_sets ORDER BY id") == before
    assert _dump(conn, "workouts") == workouts_before
    assert _rows(conn, "SELECT id, email, name, picture_url, is_root, height_cm FROM users ORDER BY id") == users_before
    assert "locale" in {c["name"] for c in inspect(conn).get_columns("users")}


def test_the_catalog_tables_and_unique_slug_indexes_exist(conn):
    apply_catalog_migrations(conn)

    tables = set(inspect(conn).get_table_names())
    assert {"exercise_names", "muscle_names", "exercise_muscles", "exercise_instructions"} <= tables
    indexes = {i["name"] for t in ("muscles", "exercises") for i in inspect(conn).get_indexes(t) if i["unique"]}
    assert {"ix_muscles_slug", "ix_exercises_slug"} <= indexes


def test_a_duplicate_slug_is_rejected_by_the_unique_index(conn):
    apply_catalog_migrations(conn)

    with pytest.raises(Exception):
        conn.execute(text("UPDATE exercises SET slug = 'plancha' WHERE name = 'flexiones'"))


def test_ensure_schema_alone_adds_columns_without_backfilling(conn):
    added = ensure_catalog_schema(conn)

    assert ("exercises", "slug") in added and ("users", "locale") in added
    assert _rows(conn, "SELECT COUNT(*) FROM exercises WHERE slug IS NOT NULL") == [(0,)]
    assert ensure_catalog_schema(conn) == set()  # second run adds nothing


def test_the_first_error_stops_the_migration(conn):
    conn.execute(text("DROP TABLE exercise_sets"))  # the default-unit step cannot run
    conn.commit()

    with pytest.raises(Exception):
        apply_catalog_migrations(conn)


def test_migration_gives_every_exercise_one_primary_muscle_row_and_runs_twice_safely(conn):
    apply_catalog_migrations(conn)

    rows = _rows(conn, "SELECT e.name, m.muscle_id, e.muscle_id, m.role FROM exercise_muscles m JOIN exercises e ON e.id = m.exercise_id")
    assert len(rows) == len(EXERCISES) + 1  # the cardio exercise too
    assert all(r[1] == r[2] and r[3] == "primary" for r in rows)
    first = _dump(conn, "exercise_muscles")
    apply_catalog_migrations(conn)
    assert _dump(conn, "exercise_muscles") == first


def test_migration_keeps_extra_muscle_rows_and_makes_the_own_muscle_primary(conn):
    apply_catalog_migrations(conn)
    plancha = _rows(conn, "SELECT id FROM exercises WHERE name = 'plancha'")[0][0]
    conn.execute(text("UPDATE exercise_muscles SET role = 'secondary' WHERE exercise_id = :e"), {"e": plancha})
    conn.execute(text("INSERT INTO exercise_muscles (exercise_id, muscle_id, role) VALUES (:e, 'm2', 'secondary')"), {"e": plancha})
    conn.commit()
    apply_catalog_migrations(conn)
    roles = dict(_rows(conn, f"SELECT muscle_id, role FROM exercise_muscles WHERE exercise_id = '{plancha}'"))
    assert roles == {"m1": "primary", "m2": "secondary"}
