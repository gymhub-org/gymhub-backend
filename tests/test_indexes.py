"""The query indexes are created on an existing database, idempotently."""
from sqlalchemy import create_engine, inspect, text

from app import indexes, models
from app.database import Base


def index_columns(engine, table):
    return {tuple(i["column_names"]) for i in inspect(engine).get_indexes(table)}


def test_a_database_that_predates_the_indexes_gets_them_and_a_rerun_changes_nothing():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    assert ("user_id", "start_time") not in index_columns(engine, "workouts")
    with engine.connect() as conn:
        indexes.ensure_indexes(conn)
        indexes.ensure_indexes(conn)
    assert ("user_id", "start_time") in index_columns(engine, "workouts")
    assert ("workout_id",) in index_columns(engine, "exercise_sets")
    assert ("exercise_id",) in index_columns(engine, "exercise_sets")
    assert ("user_id", "date") in index_columns(engine, "sleep_logs")
    assert ("user_id", "date") in index_columns(engine, "daily_health")


def test_the_application_startup_creates_them_on_its_own_database():
    import app.main  # noqa: F401,PLC0415  - importing it runs the startup sequence
    from app.database import engine  # noqa: PLC0415

    names = {i["name"] for t in ("workouts", "exercise_sets", "sleep_logs", "daily_health")
             for i in inspect(engine).get_indexes(t)}
    assert {name for name, _, _ in indexes.INDEXES} <= names


def test_the_workout_list_query_uses_the_user_start_index():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with engine.connect() as conn:
        indexes.ensure_indexes(conn)
        plan = conn.execute(text(
            "EXPLAIN QUERY PLAN SELECT * FROM workouts WHERE user_id = 'u' AND start_time >= '2026-01-01' "
            "ORDER BY start_time DESC"
        )).fetchall()
    assert any("ix_workouts_user_start" in str(row) for row in plan)
    assert models.Workout  # the model under test is the one the plan was made for
