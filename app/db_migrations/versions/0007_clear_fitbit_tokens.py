"""Clear the legacy Fitbit tokens.

Revision ID: 0007
Revises: 0006

The columns stay so that the previous release still runs; a later release can drop them.
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE user_tokens SET fitbit_access_token = NULL, fitbit_refresh_token = NULL")


def downgrade() -> None:
    """The tokens cannot be restored; they were unusable since the Fitbit API was removed."""
