"""Remember which Calendar events GymHub created.

Revision ID: 0003
Revises: 0002

Existing workouts stay false: nothing recorded whether their event was created or imported, so
those events are never deleted automatically.
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workouts",
        sa.Column("google_event_created", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    with op.batch_alter_table("workouts") as batch:
        batch.drop_column("google_event_created")
