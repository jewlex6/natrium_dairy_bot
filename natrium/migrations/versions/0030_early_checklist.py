"""Досрочная выдача чек-листа: запрос и момент последнего использования в профиле."""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_profiles", sa.Column("early_checklist_requested_at", sa.DateTime(timezone=True)))
    op.add_column("user_profiles", sa.Column("early_checklist_used_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("user_profiles", "early_checklist_used_at")
    op.drop_column("user_profiles", "early_checklist_requested_at")
