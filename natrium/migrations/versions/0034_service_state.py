"""Состояние службы бота и журнал простоев."""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "service_state",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("failure_at", sa.DateTime(timezone=True)),
        sa.Column("failure_reason", sa.String(16)),
        sa.CheckConstraint("id = 1", name=op.f("ck_service_state_single_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_state")),
    )
    op.create_table(
        "service_outages",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("reason", sa.String(16), nullable=False),
        sa.CheckConstraint("reason IN ('bot', 'telegram', 'scheduler')", name=op.f("ck_service_outages_reason")),
        sa.CheckConstraint("ended_at >= started_at", name=op.f("ck_service_outages_period")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_outages")),
    )
    op.create_index(
        "uq_service_outages_open", "service_outages", ["ended_at"], unique=True,
        postgresql_where=sa.text("ended_at IS NULL"), postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    op.drop_table("service_outages")
    op.drop_table("service_state")
