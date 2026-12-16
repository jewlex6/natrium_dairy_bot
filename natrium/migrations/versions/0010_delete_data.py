"""Подтверждение удаления данных и отзыв сессий дневника."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_profiles", sa.Column("delete_data_token", sa.String(32), nullable=True))
    op.add_column("user_profiles", sa.Column("delete_data_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("user_profiles", sa.Column("diary_sessions_revoked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("user_profiles", "diary_sessions_revoked_at")
    op.drop_column("user_profiles", "delete_data_expires_at")
    op.drop_column("user_profiles", "delete_data_token")
