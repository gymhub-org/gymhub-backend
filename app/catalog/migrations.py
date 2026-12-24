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
import uuid
from contextlib import contextmanager

from sqlalchemy import inspect, text

from ..database import Base
from ..set_model import canonical_unit, legacy_fields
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
    # Set model (spec 2.5): one row = one set; the legacy value/measurement columns stay.
    ("exercises", "tracking_type", "VARCHAR"),
    ("muscles", "kind", "VARCHAR"),
    ("exercise_sets", "set_number", "INTEGER"),
    ("exercise_sets", "reps", "INTEGER"),
    ("exercise_sets", "weight_kg", "FLOAT"),
    ("exercise_sets", "duration_s", "FLOAT"),
    ("exercise_sets", "distance_m", "FLOAT"),
]

_CATALOG_TABLES = [
    t.__table__ for t in (MuscleName, ExerciseName, ExerciseMuscle, ExerciseInstruction)
]
_COUNTED = ("users", "muscles", "exercises", "exercise_sets", "muscle_names", "exercise_names", "exercise_muscles")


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


_TRACKING_OF_UNIT = {"kg": "weight_reps", "reps": "reps", "s": "duration", "min": "duration"}
_TRACKING_ORDER = ("weight_reps", "reps", "duration")  # tie-break, most common first
FALLBACK_TRACKING_TYPE = "weight_reps"


def _backfill_set_model(conn) -> None:
    """Fill the set-model columns of legacy rows. Only rows without a ``set_number`` are touched,
    so a second run changes nothing and a row written later by old code is picked up.

    ``reps`` stays empty for weighted rows (the real count was never stored). ``set_number`` is
    1, 2, 3... per (workout, exercise) in id order: arbitrary but stable, nothing depends on it.
    """
    taken = {
        (r.workout_id, r.exercise_id): r.top
        for r in conn.execute(text(
            "SELECT workout_id, exercise_id, MAX(set_number) AS top FROM exercise_sets "
            "WHERE set_number IS NOT NULL GROUP BY workout_id, exercise_id"))
    }
    rows = conn.execute(text(
        "SELECT id, workout_id, exercise_id, value, measurement FROM exercise_sets "
        "WHERE set_number IS NULL ORDER BY workout_id, exercise_id, id")).fetchall()
    updates = []
    for row in rows:
        key = (row.workout_id, row.exercise_id)
        taken[key] = taken.get(key, 0) + 1
        fields = {"reps": None, "weight_kg": None, "duration_s": None, "distance_m": None}
        fields.update(legacy_fields(row.value, row.measurement))
        updates.append({"id": row.id, "set_number": taken[key], **fields})
    if updates:
        conn.execute(text(
            "UPDATE exercise_sets SET set_number = :set_number, reps = :reps, weight_kg = :weight_kg, "
            "duration_s = :duration_s, distance_m = :distance_m WHERE id = :id"), updates)
    conn.execute(text("UPDATE muscles SET kind = 'strength' WHERE kind IS NULL"))
    _backfill_tracking_types(conn)
    conn.commit()


def _backfill_tracking_types(conn) -> None:
    """Exercises without a tracking type get the one of their most used measurement."""
    tally: dict[str, dict[str, int]] = {}
    for row in conn.execute(text(
            "SELECT exercise_id, measurement, COUNT(*) AS n FROM exercise_sets GROUP BY exercise_id, measurement")):
        unit = canonical_unit(row.measurement)
        if unit:
            kind = _TRACKING_OF_UNIT[unit]
            tally.setdefault(row.exercise_id, {}).setdefault(kind, 0)
            tally[row.exercise_id][kind] += row.n
    for row in conn.execute(text("SELECT id FROM exercises WHERE tracking_type IS NULL")).fetchall():
        counts = tally.get(row.id)
        kind = (max(_TRACKING_ORDER, key=lambda k: counts.get(k, 0)) if counts else FALLBACK_TRACKING_TYPE)
        conn.execute(text("UPDATE exercises SET tracking_type = :t WHERE id = :i"), {"t": kind, "i": row.id})


CARDIO = "cardio"  # name of the cardio muscle and of the one cardio exercise


def _ensure_cardio_catalog(conn) -> None:
    """Make sure the ``cardio`` muscle (kind ``cardio``) and the ``cardio`` exercise exist.

    Health activities are recorded on that exercise (``app/services/cardio.py``), which never
    creates catalog rows. Runs before the slug/name backfills so new rows get their identity.
    """
    muscle_id = conn.execute(text("SELECT id FROM muscles WHERE name = :n"), {"n": CARDIO}).scalar()
    if muscle_id is None:
        muscle_id = str(uuid.uuid4())
        conn.execute(text("INSERT INTO muscles (id, name, kind) VALUES (:i, :n, 'cardio')"), {"i": muscle_id, "n": CARDIO})
    else:
        conn.execute(text("UPDATE muscles SET kind = 'cardio' WHERE id = :i AND (kind IS NULL OR kind != 'cardio')"),
                     {"i": muscle_id})
    # Slug too: the owner mapping renames the exercise "Cardio" and keeps its slug.
    if conn.execute(text("SELECT id FROM exercises WHERE name = :n OR slug = :n"), {"n": CARDIO}).scalar() is None:
        conn.execute(
            text("INSERT INTO exercises (id, name, muscle_id, tracking_type, source, status) "
                 "VALUES (:i, :n, :m, 'cardio', 'legacy', 'active')"),
            {"i": str(uuid.uuid4()), "n": CARDIO, "m": muscle_id},
        )
    conn.commit()


def _reassign_cardio_exercise(conn) -> None:
    """Move a pre-existing ``cardio`` exercise (it lived under ``abdomen``) to the cardio muscle.

    Only while its tracking type is not yet ``cardio``, so it happens once and an owner who later
    moves the exercise is not overruled at the next startup. Its ``min`` rows were converted to
    ``duration_s`` by the set-model backfill.
    """
    conn.execute(text(
        "UPDATE exercises SET tracking_type = 'cardio', "
        "muscle_id = (SELECT id FROM muscles WHERE name = :n) "
        "WHERE (name = :n OR slug = :n) AND (tracking_type IS NULL OR tracking_type != 'cardio')"), {"n": CARDIO})
    conn.commit()


# (table, column, referenced table): the two foreign keys that must not cascade (spec 2.6)
_RESTRICTED = (("exercises", "muscle_id", "muscles"), ("exercise_sets", "exercise_id", "exercises"))


def _restrict_catalog_foreign_keys(conn) -> None:
    """PostgreSQL: make ``exercises.muscle_id`` and ``exercise_sets.exercise_id`` ``ON DELETE RESTRICT``.

    Guarded: the real constraint name and delete rule are read from ``pg_constraint``; a
    constraint that already restricts is left alone and a missing one is skipped. Each change is a
    single ``ALTER TABLE`` (drop and re-add under the same name), so it is atomic. Other databases
    do nothing: SQLite cannot alter a constraint and does not enforce them by default.
    """
    if conn.dialect.name != "postgresql":
        return
    for table, column, referenced in _RESTRICTED:
        found = conn.execute(
            text(
                "SELECT con.conname, con.confdeltype FROM pg_constraint con "
                "JOIN pg_class rel ON rel.oid = con.conrelid "
                "JOIN pg_class ref ON ref.oid = con.confrelid "
                "JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = con.conkey[1] "
                "WHERE con.contype = 'f' AND rel.relname = :table AND ref.relname = :ref "
                "AND att.attname = :column AND array_length(con.conkey, 1) = 1 "
                "AND rel.relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = current_schema())"
            ),
            {"table": table, "column": column, "ref": referenced},
        ).first()
        if found is None or found[1] == "r":
            continue
        name = '"' + found[0].replace('"', '""') + '"'
        conn.execute(text(
            f"ALTER TABLE {table} DROP CONSTRAINT {name}, "  # identifiers are constants or read from the catalog
            f"ADD CONSTRAINT {name} FOREIGN KEY ({column}) REFERENCES {referenced} (id) ON DELETE RESTRICT"
        ))
        logger.info("catalog migration: %s.%s is now ON DELETE RESTRICT", table, column)
    conn.commit()


def _backfill_primary_muscle_rows(conn) -> None:
    """Every exercise gets one ``primary`` ``exercise_muscles`` row for its own ``muscle_id`` (spec 2.1).

    Rows that exist are kept (extra muscles of an imported exercise); a row of the exercise's own
    muscle that is not primary becomes primary. Idempotent.
    """
    conn.execute(text(
        "INSERT INTO exercise_muscles (exercise_id, muscle_id, role) "
        "SELECT e.id, e.muscle_id, 'primary' FROM exercises e WHERE NOT EXISTS "
        "(SELECT 1 FROM exercise_muscles m WHERE m.exercise_id = e.id AND m.muscle_id = e.muscle_id)"
    ))
    conn.execute(text(
        "UPDATE exercise_muscles SET role = 'primary' WHERE role != 'primary' AND EXISTS "
        "(SELECT 1 FROM exercises e WHERE e.id = exercise_muscles.exercise_id AND e.muscle_id = exercise_muscles.muscle_id)"
    ))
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
        _ensure_cardio_catalog(conn)
        _backfill_muscles(conn)
        _backfill_exercises(conn)
        _backfill_set_model(conn)
        _reassign_cardio_exercise(conn)
        _restrict_catalog_foreign_keys(conn)
        _backfill_primary_muscle_rows(conn)
        _create_unique_indexes(conn)
        after = _counts(conn)
    logger.info("catalog migration counts before=%s after=%s", before, after)
