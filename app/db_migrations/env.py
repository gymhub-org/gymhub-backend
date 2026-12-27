"""Alembic environment: runs on the connection ``app.migrate`` passes in, or on ``DATABASE_URL``."""
from alembic import context

from app import catalog, models  # noqa: F401  (registers every table on Base.metadata)
from app.database import Base, engine

# Indexes made by revisions that the models do not declare: ignored by ``alembic check``.
_UNDECLARED_INDEXES = {
    "ix_workouts_user_start",
    "ix_exercise_sets_workout",
    "ix_exercise_sets_exercise",
    "ix_sleep_logs_user_date",
    "ix_daily_health_user_date",
    "ix_muscles_slug",
    "ix_exercises_slug",
}


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    return not (type_ == "index" and name in _UNDECLARED_INDEXES)


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if connection is not None:
    _run(connection)
else:
    with engine.connect() as own_connection:
        _run(own_connection)
