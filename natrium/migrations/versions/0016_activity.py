"""Ручной журнал тренировок и входы исторического расчёта daily."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("nutrition_goal_versions", sa.Column("activity_context", JSONB(none_as_null=True)))
    op.create_table(
        "activity_entries",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="manual"),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("local_date", sa.Date()),
        sa.Column("data", JSONB(none_as_null=True)),
        sa.PrimaryKeyConstraint("user_id", "source", "id", name=op.f("pk_activity_entries")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"],
            name=op.f("fk_activity_entries_user_id_telegram_users"), ondelete="CASCADE",
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_activity_entries_positive_version")),
        sa.CheckConstraint(
            "(local_date IS NULL) = (data IS NULL)", name=op.f("ck_activity_entries_date_with_data"),
        ),
    )
    op.create_index("ix_activity_entries_user_id_local_date", "activity_entries", ["user_id", "local_date"])


def downgrade() -> None:
    op.drop_index("ix_activity_entries_user_id_local_date", table_name="activity_entries")
    op.drop_table("activity_entries")
    op.drop_column("nutrition_goal_versions", "activity_context")
