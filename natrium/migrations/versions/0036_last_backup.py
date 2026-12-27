"""Время последней удачной резервной копии: за ним следит сторож."""

import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("service_state", sa.Column("last_backup_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("service_state", "last_backup_at")
