"""Indexes for the queries every page runs (workouts by user and date, sets by workout or exercise, health by day).

``Base.metadata.create_all`` never adds an index to a table that already exists, so they are created at
startup with ``CREATE INDEX IF NOT EXISTS`` (PostgreSQL and SQLite both support it): idempotent, and a
no-op once they are there. The index names and columns are constants of this module, never user input.
"""
from sqlalchemy import text

# (index name, table, columns)
INDEXES = (
    ("ix_workouts_user_start", "workouts", "user_id, start_time"),
    ("ix_exercise_sets_workout", "exercise_sets", "workout_id"),
    ("ix_exercise_sets_exercise", "exercise_sets", "exercise_id"),
    ("ix_sleep_logs_user_date", "sleep_logs", "user_id, date"),
    ("ix_daily_health_user_date", "daily_health", "user_id, date"),
)


def ensure_indexes(conn) -> None:
    """Create the missing indexes. Safe to run on every startup, and from several workers."""
    for name, table, columns in INDEXES:
        conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})"))
    conn.commit()
