"""Identify users by their Google account id.

Revision ID: 0005
Revises: 0004

Fills it from the id recorded at sign-in, when only one user has it; the rest are linked by verified
email at their next sign-in.
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("google_sub", sa.String(), nullable=True))
    op.execute(
        "UPDATE users SET google_sub = (SELECT t.google_id FROM user_tokens t WHERE t.user_id = users.id "
        "AND t.google_id IS NOT NULL "
        "AND (SELECT COUNT(*) FROM user_tokens o WHERE o.google_id = t.google_id) = 1)"
    )
    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_users_google_sub", "users")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("google_sub")
