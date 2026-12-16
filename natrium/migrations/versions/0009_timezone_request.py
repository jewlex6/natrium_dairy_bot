"""Одноразовый запрос определения часового пояса."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_profiles", sa.Column("timezone_request", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("user_profiles", "timezone_request")
