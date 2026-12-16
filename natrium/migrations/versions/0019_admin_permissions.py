"""Разрешения, ограничение входа и аудит админки."""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("admin_users", sa.Column("role", sa.String(32), nullable=False, server_default="admin"))
    op.create_table(
        "admin_audit_events",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("admin_users.id", ondelete="SET NULL")),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("object_key", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("telegram_users.id", ondelete="CASCADE")),
    )
    op.create_index(op.f("ix_admin_audit_events_user_id"), "admin_audit_events", ["user_id"])
    op.create_table(
        "admin_login_limits",
        sa.Column("key", sa.String(72), primary_key=True),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(op.f("ix_admin_login_limits_expires_at"), "admin_login_limits", ["expires_at"])
    op.create_table(
        "admin_ai_calls",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("cost_usd", sa.Numeric(20, 10)),
        sa.CheckConstraint("kind IN ('recognition', 'addition', 'transcription')", name=op.f("ck_admin_ai_calls_kind")),
        sa.CheckConstraint(
            "state IN ('succeeded', 'refused', 'failed', 'timeout', 'cancelled')", name=op.f("ck_admin_ai_calls_state"),
        ),
        sa.CheckConstraint(
            "cost_usd >= 0 AND cost_usd <> 'NaN'::numeric", name=op.f("ck_admin_ai_calls_cost_nonnegative"),
        ),
    )
    op.create_index(op.f("ix_admin_ai_calls_day"), "admin_ai_calls", ["day"])


def downgrade() -> None:
    op.drop_table("admin_ai_calls")
    op.drop_table("admin_login_limits")
    op.drop_table("admin_audit_events")
    op.drop_column("admin_users", "role")
