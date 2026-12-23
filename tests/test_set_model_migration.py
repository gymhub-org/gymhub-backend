"""Set model schema + backfill (spec 2.5, PR 1d), from the schema production has today.

The tables are raw DDL of the schema before any catalog or set-model change; fixture rows are raw
SQL; the oracle is the stored state read back after each run.
"""
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.catalog import apply_catalog_migrations
from test_catalog_migrations import CURRENT_SCHEMA

# exercise -> legacy sets (value, measurement), in insertion (= id) order within the exercise
SETS = {
    "bench": [("80", "kg"), ("82.5", "kgs"), ("12", "rep"), ("0", "kg")],
    "pullup": [("10", "reps"), ("8", "rep"), ("12.5", "reps"), ("8", "kg")],
    "plank": [("45", "s"), ("60", "seg"), ("x", "s")],
    "bike": [("20", "min"), ("1,5", "mins"), ("30", "min"), ("30", "min")],
    "odd": [("3", "series"), ("bodyweight", "kg"), ("-5", "kg"), ("inf", "s"), ("7", "")],
    "unused": [],
}
WORKOUT_OF = {"bench": "w1", "pullup": "w1", "plank": "w2", "bike": "w2", "odd": "w1", "unused": "w1"}


@pytest.fixture
def conn():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    with engine.connect() as c:
        for ddl in CURRENT_SCHEMA:
            c.execute(text(ddl))
        c.execute(text("INSERT INTO users (id, email, is_root) VALUES ('u1', 'a@test.com', 0)"))
        c.execute(text("INSERT INTO muscles (id, name) VALUES ('m1', 'pecho'), ('m2', 'abdomen')"))
        for wid in ("w1", "w2"):
            c.execute(
                text("INSERT INTO workouts (id, user_id, start_time, end_time, title) "
                     "VALUES (:w, 'u1', '2026-05-01 10:00', '2026-05-01 11:00', 'W')"),
                {"w": wid},
            )
        n = 0
        for name, sets in SETS.items():
            c.execute(text("INSERT INTO exercises (id, name, muscle_id) VALUES (:i, :i, 'm1')"), {"i": name})
            for value, unit in sets:
                n += 1
                c.execute(
                    text("INSERT INTO exercise_sets (id, workout_id, exercise_id, value, measurement, is_completed) "
                         "VALUES (:id, :w, :e, :v, :m, 1)"),
                    {"id": f"s{n:03d}", "w": WORKOUT_OF[name], "e": name, "v": value, "m": unit},
                )
        c.commit()
        yield c


def _sets(conn, exercise):
    rows = conn.execute(
        text("SELECT value, measurement, set_number, reps, weight_kg, duration_s, distance_m "
             "FROM exercise_sets WHERE exercise_id = :e ORDER BY id"),
        {"e": exercise},
    ).fetchall()
    return [tuple(r) for r in rows]


def _legacy(conn):
    return [tuple(r) for r in conn.execute(text(
        "SELECT id, workout_id, exercise_id, value, measurement, is_completed FROM exercise_sets ORDER BY id"))]


def test_the_schema_gains_only_nullable_columns(conn):
    apply_catalog_migrations(conn)

    sets = {c["name"]: c for c in inspect(conn).get_columns("exercise_sets")}
    assert {"set_number", "reps", "weight_kg", "duration_s", "distance_m"} <= set(sets)
    assert all(sets[c]["nullable"] for c in ("set_number", "reps", "weight_kg", "duration_s", "distance_m"))
    assert "tracking_type" in {c["name"] for c in inspect(conn).get_columns("exercises")}
    assert "kind" in {c["name"] for c in inspect(conn).get_columns("muscles")}


def test_weighted_legacy_rows_fill_weight_and_leave_reps_empty(conn):
    apply_catalog_migrations(conn)

    bench = _sets(conn, "bench")
    assert [(r[4], r[3]) for r in bench] == [(80.0, None), (82.5, None), (None, 12), (0.0, None)]
    assert [r[0:2] for r in bench][0] == ("80", "kg")  # legacy pair intact


def test_reps_rows_fill_reps_only_when_the_value_is_an_integer(conn):
    apply_catalog_migrations(conn)

    pullup = _sets(conn, "pullup")
    assert [r[3] for r in pullup] == [10, 8, None, None]  # 12.5 reps cannot be a count
    assert pullup[3][4] == 8.0  # the kg row of the same exercise is a weight


def test_seconds_stay_and_minutes_become_seconds(conn):
    apply_catalog_migrations(conn)

    assert [r[5] for r in _sets(conn, "plank")] == [45.0, 60.0, None]  # "x" is not a number
    assert [r[5] for r in _sets(conn, "bike")] == [1200.0, 90.0, 1800.0, 1800.0]


def test_unparseable_rows_are_kept_with_every_new_value_empty(conn):
    apply_catalog_migrations(conn)

    for row in _sets(conn, "odd"):
        assert row[3:] == (None, None, None, None)  # reps, weight, duration, distance
        assert row[2] is not None  # but they still get a set number


def test_set_number_is_one_based_and_unique_per_workout_and_exercise(conn):
    apply_catalog_migrations(conn)

    per_group = {}
    for exercise_id, workout_id, number in conn.execute(
        text("SELECT exercise_id, workout_id, set_number FROM exercise_sets")
    ):
        per_group.setdefault((workout_id, exercise_id), []).append(number)
    assert all(sorted(nums) == list(range(1, len(nums) + 1)) for nums in per_group.values())
    assert [r[2] for r in _sets(conn, "bench")] == [1, 2, 3, 4]  # stable: ordered by id


def test_tracking_type_is_the_one_of_the_most_used_measurement(conn):
    apply_catalog_migrations(conn)

    types = dict(conn.execute(text("SELECT name, tracking_type FROM exercises")).fetchall())
    assert types == {
        "bench": "weight_reps",  # kg + kgs beat rep
        "pullup": "reps",  # reps + rep beat kg
        "plank": "duration",
        "bike": "duration",  # min and mins
        "odd": "weight_reps",  # kg has the most known rows; unknown units are ignored
        "unused": "weight_reps",  # fallback
        "cardio": "cardio",  # guaranteed by the migration
    }


def test_muscles_default_to_the_strength_kind(conn):
    apply_catalog_migrations(conn)

    kinds = dict(conn.execute(text("SELECT name, kind FROM muscles")).fetchall())
    assert kinds.pop("cardio") == "cardio"  # the only cardio muscle, created by the migration
    assert set(kinds.values()) == {"strength"}


def test_every_legacy_row_is_kept_and_its_legacy_columns_never_change(conn):
    before = _legacy(conn)

    apply_catalog_migrations(conn)
    apply_catalog_migrations(conn)

    assert _legacy(conn) == before


def test_the_second_run_is_a_no_op(conn):
    apply_catalog_migrations(conn)
    snapshot = [tuple(r) for r in conn.execute(text("SELECT * FROM exercise_sets ORDER BY id"))]
    exercises = [tuple(r) for r in conn.execute(text("SELECT id, tracking_type FROM exercises ORDER BY id"))]

    apply_catalog_migrations(conn)

    assert [tuple(r) for r in conn.execute(text("SELECT * FROM exercise_sets ORDER BY id"))] == snapshot
    assert [tuple(r) for r in conn.execute(text("SELECT id, tracking_type FROM exercises ORDER BY id"))] == exercises


def test_rows_created_after_the_first_run_are_numbered_after_the_existing_ones(conn):
    apply_catalog_migrations(conn)
    conn.execute(text(
        "INSERT INTO exercise_sets (id, workout_id, exercise_id, value, measurement, is_completed) "
        "VALUES ('s999', 'w1', 'bench', '90', 'kg', 1)"))  # written by old code: no set_number
    conn.commit()

    apply_catalog_migrations(conn)

    last = _sets(conn, "bench")[-1]
    assert (last[2], last[4]) == (5, 90.0)
    assert [r[2] for r in _sets(conn, "bench")][:4] == [1, 2, 3, 4]  # earlier rows keep their numbers
