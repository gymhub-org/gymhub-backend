"""Recompute the stored normalized names that hold a Turkish dotless i.

Revision ID: 0011
Revises: 0010

Data only. The old normalization turned "ı" into a space. A row whose new text the same owner already
has in that locale is left as it is.
"""
import sqlalchemy as sa
from alembic import op

from app import catalog

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# Constants of this revision, never user input.
_TABLES = (("exercise_names", "exercise_id"), ("muscle_names", "muscle_id"))


def upgrade() -> None:
    conn = op.get_bind()
    for table, owner in _TABLES:
        rows = conn.execute(sa.text(f"SELECT id, name FROM {table} WHERE name LIKE '%ı%'")).fetchall()
        for row in rows:
            conn.execute(sa.text(
                f"UPDATE {table} SET normalized = :n WHERE id = :i AND NOT EXISTS (SELECT 1 FROM {table} other "
                f"WHERE other.{owner} = {table}.{owner} AND other.locale = {table}.locale AND other.normalized = :n)"
            ), {"n": catalog.normalize(row.name), "i": row.id})


def downgrade() -> None:
    """The previous release reads the new text too; nothing to undo."""
