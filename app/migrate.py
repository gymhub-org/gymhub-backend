"""Bring the database to the current schema. Run once per deployment, before the workers start:

    python -m app.migrate

Schema changes are Alembic revisions (``app/db_migrations``, see ``docs/migrations.md``). The rest of
this module is the older startup code: columns of databases that predate Alembic, plus the idempotent
catalog backfills and seeds. Retire it step by step; add nothing to it.
"""
import logging
import os
import re
import uuid

from dotenv import load_dotenv

# Must run before the app modules that read settings at import time.
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from . import catalog, crypto, startup_lock, token_migration  # noqa: E402
from .database import engine  # noqa: E402

logger = logging.getLogger(__name__)

_SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "db_migrations")


# Lightweight additive column migrations for deployments whose schema predates
# a column. Every (table, column, type) here is a hardcoded constant defined in
# source — never user input — so this is not a SQL-injection vector. As
# defense-in-depth we still validate each identifier against a strict pattern
# before composing any DDL, and reject anything that does not match.
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COLUMN_MIGRATIONS = [
    ("exercises", "video_url_1", "TEXT"),
    ("exercises", "video_url_2", "TEXT"),
    ("exercises", "image_url", "TEXT"),
    ("exercises", "media_fetched_at", "TIMESTAMP"),
    ("users", "height_cm", "FLOAT"),
    ("chat_usage", "window_start", "TIMESTAMP"),
    ("chat_messages", "cards", "JSON"),
    ("fitbit_data", "calendar_fix_applied", "BOOLEAN"),
]

# Provider-neutral health columns. Rows that predate them are legacy Fitbit data.
_HEALTH_COLUMN_MIGRATIONS = [
    ("user_tokens", "health_user_id", "VARCHAR"),
    ("user_tokens", "health_legacy_user_id", "VARCHAR"),
    ("user_tokens", "health_access_token", "VARCHAR"),
    ("user_tokens", "health_refresh_token", "VARCHAR"),
    ("user_tokens", "health_token_expires_at", "TIMESTAMP"),
    ("user_tokens", "health_scopes", "VARCHAR"),
    ("user_tokens", "health_last_synced_at", "TIMESTAMP"),
    ("sleep_logs", "provider", "VARCHAR NOT NULL DEFAULT 'fitbit_legacy'"),
    ("sleep_logs", "external_id", "VARCHAR"),
    ("daily_health", "provider", "VARCHAR NOT NULL DEFAULT 'fitbit_legacy'"),
    ("fitbit_data", "provider", "VARCHAR NOT NULL DEFAULT 'fitbit_legacy'"),
    ("fitbit_data", "external_id", "VARCHAR"),
]


def _add_column_if_missing(conn, table: str, column: str, col_type: str) -> None:
    """Add a column via ALTER TABLE, ignoring the error if it already exists.

    Identifiers are validated against `_SAFE_IDENTIFIER` first; the column type
    comes from the trusted constant list above, so no value is interpolated
    from external input.
    """
    if not (_SAFE_IDENTIFIER.match(table) and _SAFE_IDENTIFIER.match(column)):
        raise ValueError(f"Unsafe identifier in migration: {table}.{column}")
    try:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))
        conn.commit()
    except SQLAlchemyError:
        # Column already present (or otherwise non-applicable) — safe to skip.
        conn.rollback()


def apply_health_migrations(conn) -> None:
    """Add the neutral health columns and backfill ``external_id`` from legacy ids.

    Idempotent: safe to run on every startup.
    """
    for table, column, col_type in _HEALTH_COLUMN_MIGRATIONS:
        _add_column_if_missing(conn, table, column, col_type)
    for table in ("sleep_logs", "fitbit_data"):
        try:
            conn.execute(text(
                f"UPDATE {table} SET external_id = fitbit_log_id "
                "WHERE external_id IS NULL AND fitbit_log_id IS NOT NULL"
            ))
            conn.commit()
        except SQLAlchemyError:
            conn.rollback()


def _adopt_legacy_columns(conn) -> None:
    """Add the columns that a database created before Alembic may still lack."""
    for table, column, col_type in _COLUMN_MIGRATIONS:
        _add_column_if_missing(conn, table, column, col_type)
    apply_health_migrations(conn)
    catalog.ensure_catalog_schema(conn)
    _add_column_if_missing(
        conn, "exercise_requests", "exercise_id", "VARCHAR REFERENCES exercises(id) ON DELETE SET NULL"
    )


def upgrade_schema(conn, revision: str = "head") -> None:
    """Run the Alembic revisions up to ``revision`` on ``conn``."""
    config = Config()
    config.set_main_option("script_location", _SCRIPTS)
    config.attributes["connection"] = conn
    command.upgrade(config, revision)
    conn.commit()


def _backfill_approved_requests(conn) -> None:
    """Create the missing exercise of approved requests that have none."""
    # Backfill: create missing exercises for approved requests where exercise_id is NULL
    try:
        orphans = conn.execute(text(
            "SELECT er.id, er.type, er.exercise_name, er.muscle_id, er.muscle_name "
            "FROM exercise_requests er "
            "WHERE er.status = 'approved' AND er.exercise_id IS NULL"
        )).fetchall()
        for row in orphans:
            existing = conn.execute(
                text("SELECT id FROM exercises WHERE name = :name"),
                {"name": row.exercise_name},
            ).fetchone()
            if existing:
                ex_id = existing[0]
            else:
                muscle_id = row.muscle_id
                if not muscle_id and row.muscle_name:
                    m = conn.execute(
                        text("SELECT id FROM muscles WHERE name = :n"),
                        {"n": row.muscle_name},
                    ).fetchone()
                    if m:
                        muscle_id = m[0]
                if not muscle_id:
                    continue
                ex_id = str(uuid.uuid4())
                conn.execute(
                    text("INSERT INTO exercises (id, name, muscle_id) VALUES (:id, :name, :muscle_id)"),
                    {"id": ex_id, "name": row.exercise_name, "muscle_id": muscle_id},
                )
            conn.execute(
                text("UPDATE exercise_requests SET exercise_id = :ex_id WHERE id = :req_id"),
                {"ex_id": ex_id, "req_id": row.id},
            )
        conn.commit()
    except Exception:  # deliberate: startup migration: never stop the API from starting
        conn.rollback()


def migrate(target=engine) -> None:
    """Adopt an existing database, apply the revisions and run the idempotent data steps."""
    crypto.require_key()  # before touching the database
    lock = startup_lock.acquire(target)  # two containers of a rolling deploy never overlap
    try:
        with target.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            conn.commit()
            if "users" in tables and "alembic_version" not in tables:
                logger.info("Existing database without a version: adding its missing columns")
                _adopt_legacy_columns(conn)
            upgrade_schema(conn)
            token_migration.encrypt_calendar_tokens(conn)
            _backfill_approved_requests(conn)
        with Session(target) as db:
            catalog.seed_muscles(db)
        with target.connect() as conn:
            catalog.apply_catalog_migrations(conn)
        # Translated names and steps of the library exercises (does nothing until the library is imported).
        catalog.load_all_translations(lambda: Session(target))
    finally:
        startup_lock.release(lock)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    migrate()
    logger.info("Database is up to date")
