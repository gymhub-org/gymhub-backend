"""Catalog schema changes and backfill (catalog spec 3.0).

There is no Alembic: ``Base.metadata.create_all`` only creates missing tables, so the new
columns of existing tables are added here. Rules (spec 3.0):

* new columns are nullable (no ``NOT NULL`` without a default);
* backfills are idempotent, committed in small transactions, and log before/after counts;
* the first error stops the migration (it is raised, never swallowed);
* unique indexes are created **after** the backfill with ``CREATE UNIQUE INDEX IF NOT EXISTS``;
* on PostgreSQL an advisory lock keeps two containers of a rolling deploy from overlapping.

``ensure_catalog_schema`` runs before anything queries the ORM (the ORM selects the new
columns); ``apply_catalog_migrations`` runs the whole sequence and is safe to run again.
"""
import logging
from contextlib import contextmanager

from sqlalchemy import inspect, text

from ..database import Base
from .identity import (
    ensure_exercise_names,
    ensure_muscle_names,
    muscle_base_slug,
    slugify,
    unique_slug,
)
from .models import ExerciseInstruction, ExerciseMuscle, ExerciseName, MuscleName

logger = logging.getLogger(__name__)

_ADVISORY_LOCK_KEY = 7_204_001  # arbitrary constant shared by every container

# (table, column, type). Every entry is a constant of this module, never user input.
_COLUMNS = [
    ("users", "locale", "VARCHAR"),
    ("muscles", "slug", "VARCHAR"),
    ("exercises", "slug", "VARCHAR"),
    ("exercises", "source", "VARCHAR"),
    ("exercises", "source_id", "VARCHAR"),
    ("exercises", "status", "VARCHAR"),
    ("exercises", "level", "VARCHAR"),
    ("exercises", "equipment", "VARCHAR"),
    ("exercises", "mechanic", "VARCHAR"),
    ("exercises", "force", "VARCHAR"),
    ("exercises", "category", "VARCHAR"),
]

_CATALOG_TABLES = [
    t.__table__ for t in (MuscleName, ExerciseName, ExerciseMuscle, ExerciseInstruction)
]
_COUNTED = ("users", "muscles", "exercises", "exercise_sets", "muscle_names", "exercise_names")


@contextmanager
def _advisory_lock(conn):
    """Hold a PostgreSQL advisory lock while the migration runs; a no-op on other databases."""
    if conn.dialect.name != "postgresql":
        yield
        return
    conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _ADVISORY_LOCK_KEY})
    conn.commit()
    try:
        yield
    finally:
        conn.rollback()
        conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})
        conn.commit()


def _counts(conn) -> dict[str, int]:
    return {t: conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar() for t in _COUNTED}  # constants


def _add_missing_columns(conn) -> set[tuple[str, str]]:
    """Add the catalog columns that are missing; return the ``(table, column)`` pairs added."""
    added = set()
    inspector = inspect(conn)
    for table, column, col_type in _COLUMNS:
        if column in {c["name"] for c in inspector.get_columns(table)}:
            continue
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"))
        if (table, column) == ("users", "locale"):
            # Every Calendar description written so far is Spanish. Done in the same
            # transaction as the ALTER, and only when the column is new, so a later user
            # who has not chosen a language (NULL) is never overwritten.
            conn.execute(text("UPDATE users SET locale = 'es' WHERE locale IS NULL"))
        conn.commit()
        added.add((table, column))
    return added


def ensure_catalog_schema(conn) -> set[tuple[str, str]]:
    """Create the catalog tables and add the catalog columns. Idempotent."""
    with _advisory_lock(conn):
        Base.metadata.create_all(bind=conn, tables=_CATALOG_TABLES)
        conn.commit()
        return _add_missing_columns(conn)


def _backfill_muscles(conn) -> None:
    rows = conn.execute(text("SELECT id, name, slug FROM muscles ORDER BY name")).fetchall()
    taken = {r.slug for r in rows if r.slug}
    for row in rows:
        if not row.slug:
            slug = unique_slug(muscle_base_slug(row.name), taken)
            conn.execute(text("UPDATE muscles SET slug = :s WHERE id = :i"), {"s": slug, "i": row.id})
        ensure_muscle_names(conn, row.id, row.name)
    conn.commit()


def _backfill_exercises(conn) -> None:
    conn.execute(text("UPDATE exercises SET source = 'legacy' WHERE source IS NULL"))
    conn.execute(text("UPDATE exercises SET status = 'active' WHERE status IS NULL"))
    conn.commit()
    rows = conn.execute(text("SELECT id, name, slug FROM exercises ORDER BY name, id")).fetchall()
    taken = {r.slug for r in rows if r.slug}
    for row in rows:
        if not row.slug:
            slug = unique_slug(slugify(row.name), taken)
            conn.execute(text("UPDATE exercises SET slug = :s WHERE id = :i"), {"s": slug, "i": row.id})
        ensure_exercise_names(conn, row.id, row.name)
    conn.commit()


def _create_unique_indexes(conn) -> None:
    for table in ("muscles", "exercises"):
        conn.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS ix_{table}_slug ON {table} (slug)"))
    conn.commit()


def apply_catalog_migrations(conn) -> None:
    """Schema, backfill and unique indexes. Idempotent; raises at the first error."""
    ensure_catalog_schema(conn)
    with _advisory_lock(conn):
        before = _counts(conn)
        _backfill_muscles(conn)
        _backfill_exercises(conn)
        _create_unique_indexes(conn)
        after = _counts(conn)
    logger.info("catalog migration counts before=%s after=%s", before, after)
