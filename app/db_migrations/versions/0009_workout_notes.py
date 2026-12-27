"""Optional notes of a training session.

Revision ID: 0009
Revises: 0008
"""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workouts", sa.Column("notes", sa.Text(), nullable=True))


def downgrade() -> None:
    """Deletes every note: take a backup first."""
    op.drop_column("workouts", "notes")
