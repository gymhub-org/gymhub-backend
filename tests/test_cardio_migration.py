"""The cardio muscle and exercise are guaranteed by the catalog migration (spec 2.5, 1g).

Raw DDL of the schema production has today, raw SQL fixture rows, stored state as the oracle.
"""
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from app.catalog import apply_catalog_migrations
from test_catalog_migrations import CURRENT_SCHEMA


def _build(with_cardio_exercise):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    c = engine.connect()
    for ddl in CURRENT_SCHEMA:
        c.execute(text(ddl))
    c.execute(text("INSERT INTO users (id, email, is_root) VALUES ('u1', 'a@test.com', 0)"))
    c.execute(text("INSERT INTO muscles (id, name) VALUES ('m1', 'pecho'), ('m2', 'abdomen')"))
    c.execute(text("INSERT INTO workouts (id, user_id, start_time, end_time, title) "
                   "VALUES ('w1', 'u1', '2026-05-01 10:00', '2026-05-01 11:00', 'W')"))
    c.execute(text("INSERT INTO exercises (id, name, muscle_id) VALUES ('bench', 'bench', 'm1')"))
    rows = [("s1", "bench", "80", "kg"), ("s2", "bench", "82.5", "kg")]
    if with_cardio_exercise:
        c.execute(text("INSERT INTO exercises (id, name, muscle_id) VALUES ('cardio', 'cardio', 'm2')"))
        rows += [("s3", "cardio", "45", "min"), ("s4", "cardio", "30", "min")]
    for sid, ex, value, unit in rows:
        c.execute(text("INSERT INTO exercise_sets (id, workout_id, exercise_id, value, measurement, is_completed) "
                       "VALUES (:i, 'w1', :e, :v, :m, 1)"), {"i": sid, "e": ex, "v": value, "m": unit})
    c.commit()
    return c


@pytest.fixture
def conn():
    c = _build(with_cardio_exercise=True)
    yield c
    c.close()


@pytest.fixture
def fresh():
    c = _build(with_cardio_exercise=False)
    yield c
    c.close()


def _cardio(conn):
    return conn.execute(text(
        "SELECT e.id, e.tracking_type, e.slug, m.name AS muscle, m.kind FROM exercises e "
        "JOIN muscles m ON m.id = e.muscle_id WHERE e.name = 'cardio'")).fetchall()


def _snapshot(conn):
    return {
        t: [tuple(r) for r in conn.execute(text(f"SELECT * FROM {t} ORDER BY id"))]
        for t in ("muscles", "exercises", "exercise_sets", "exercise_names", "muscle_names")
    }


def test_missing_cardio_exercise_and_muscle_are_created(fresh):
    apply_catalog_migrations(fresh)
    ((_id, tracking, slug, muscle, kind),) = _cardio(fresh)
    assert (tracking, muscle, kind) == ("cardio", "cardio", "cardio")
    assert slug
    names = fresh.execute(text("SELECT COUNT(*) FROM exercise_names WHERE exercise_id = :i"), {"i": _id}).scalar()
    assert names >= 1


def test_existing_cardio_exercise_leaves_abdomen(conn):
    apply_catalog_migrations(conn)
    ((_id, tracking, _slug, muscle, kind),) = _cardio(conn)
    assert (_id, tracking, muscle, kind) == ("cardio", "cardio", "cardio", "cardio")


def test_existing_cardio_history_is_preserved(conn):
    before = conn.execute(text("SELECT id, value, measurement FROM exercise_sets WHERE exercise_id = 'cardio' ORDER BY id")).fetchall()
    apply_catalog_migrations(conn)
    after = conn.execute(text(
        "SELECT id, value, measurement, duration_s, distance_m, is_completed FROM exercise_sets "
        "WHERE exercise_id = 'cardio' ORDER BY id")).fetchall()
    assert [tuple(r)[:3] for r in after] == [tuple(r) for r in before]
    assert [(r.duration_s, r.distance_m, r.is_completed) for r in after] == [(2700.0, None, 1), (1800.0, None, 1)]


def test_a_cardio_muscle_without_kind_is_marked_cardio(fresh):
    fresh.execute(text("INSERT INTO muscles (id, name) VALUES ('m9', 'cardio')"))
    fresh.commit()
    apply_catalog_migrations(fresh)
    assert fresh.execute(text("SELECT kind FROM muscles WHERE name = 'cardio'")).scalar() == "cardio"
    assert fresh.execute(text("SELECT COUNT(*) FROM muscles WHERE name = 'cardio'")).scalar() == 1


@pytest.mark.parametrize("fixture", ["conn", "fresh"])
def test_second_run_changes_nothing(fixture, request):
    c = request.getfixturevalue(fixture)
    apply_catalog_migrations(c)
    first = _snapshot(c)
    apply_catalog_migrations(c)
    assert _snapshot(c) == first


def test_an_exercise_the_owner_moved_is_not_pulled_back(conn):
    apply_catalog_migrations(conn)
    conn.execute(text("UPDATE exercises SET muscle_id = 'm1' WHERE id = 'cardio'"))
    conn.commit()
    apply_catalog_migrations(conn)
    assert _cardio(conn)[0].muscle == "pecho"


def test_strength_rows_are_untouched(conn):
    strength = "SELECT id, value, measurement, set_number, reps, weight_kg, duration_s, distance_m FROM exercise_sets WHERE exercise_id = 'bench' ORDER BY id"
    apply_catalog_migrations(conn)
    first = [tuple(r) for r in conn.execute(text(strength))]
    assert [r[5] for r in first] == [80.0, 82.5]
    assert conn.execute(text("SELECT muscle_id FROM exercises WHERE id = 'bench'")).scalar() == "m1"


def test_a_renamed_cardio_exercise_is_found_by_its_slug_and_not_duplicated(conn):
    """The owner mapping renames the exercise "Cardio" (slug stays "cardio")."""
    apply_catalog_migrations(conn)
    conn.execute(text("UPDATE exercises SET name = 'Cardio', tracking_type = 'cardio' WHERE slug = 'cardio'"))
    conn.commit()
    apply_catalog_migrations(conn)
    assert conn.execute(text("SELECT COUNT(*) FROM exercises WHERE slug = 'cardio'")).scalar() == 1
    assert conn.execute(text("SELECT COUNT(*) FROM exercises WHERE lower(name) = 'cardio'")).scalar() == 1
