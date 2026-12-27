"""Fold the duplicate "Patada de gluteos" into the library's "Glute Kickback" (owner decision).

Revision ID: 0010
Revises: 0009

Data only. It stops, changing nothing, when the duplicate has any set, or when either exercise is missing.
"""
import logging

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_DUPLICATE_NAMES = {"patada de gluteos", "patada de glúteos"}


def _find_pair(conn):
    rows = conn.execute(sa.text("SELECT id, name, slug, source_id FROM exercises")).fetchall()
    duplicates = [r.id for r in rows if not r.source_id and r.name.strip().lower() in _DUPLICATE_NAMES]
    library = [r.id for r in rows if r.source_id == "Glute_Kickback"]
    if not library:
        library = [r.id for r in rows if r.slug == "glute-kickback" and r.id not in duplicates]
    return (duplicates[0], library[0]) if len(duplicates) == 1 and len(library) == 1 else None


def upgrade() -> None:
    conn = op.get_bind()
    pair = _find_pair(conn)
    if not pair:
        return
    ids = {"old": pair[0], "new": pair[1]}
    if conn.execute(sa.text("SELECT COUNT(*) FROM exercise_sets WHERE exercise_id = :old"), ids).scalar():
        logger.warning("The duplicate glute kickback has sets: nothing was merged")
        return
    # Its names keep resolving, as aliases of the library exercise.
    conn.execute(sa.text(
        "UPDATE exercise_names SET exercise_id = :new, kind = 'alias' WHERE exercise_id = :old AND NOT EXISTS "
        "(SELECT 1 FROM exercise_names n WHERE n.exercise_id = :new AND n.locale = exercise_names.locale "
        "AND n.normalized = exercise_names.normalized)"), ids)
    conn.execute(sa.text("UPDATE exercise_requests SET exercise_id = :new WHERE exercise_id = :old"), ids)
    for table in ("exercise_names", "exercise_muscles", "exercise_instructions"):
        conn.execute(sa.text(f"DELETE FROM {table} WHERE exercise_id = :old"), ids)  # constant table names
    conn.execute(sa.text("DELETE FROM exercises WHERE id = :old"), ids)


def downgrade() -> None:
    """The duplicate had no sets and is not recreated."""
