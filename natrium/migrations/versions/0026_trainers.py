"""Тренеры учеников и очередь уведомлений им."""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trainers",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("username", sa.String(32), nullable=False),
        sa.Column("telegram_id", sa.BigInteger()),
        sa.Column("linked_at", sa.DateTime(timezone=True)),
        sa.Column("blocked_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trainers")),
        sa.UniqueConstraint("username", name=op.f("uq_trainers_username")),
        sa.UniqueConstraint("telegram_id", name=op.f("uq_trainers_telegram_id")),
    )
    op.add_column("telegram_users", sa.Column("trainer_id", sa.BigInteger()))
    op.create_foreign_key(
        op.f("fk_telegram_users_trainer_id_trainers"), "telegram_users", "trainers", ["trainer_id"], ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_telegram_users_trainer_id"), "telegram_users", ["trainer_id"])
    op.create_table(
        "trainer_notifications",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("trainer_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("ref_key", sa.String(128), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(16), server_default="pending", nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("message_id", sa.BigInteger()),
        sa.Column("last_error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "state IN ('pending', 'sending', 'sent', 'uncertain', 'failed')",
            name=op.f("ck_trainer_notifications_state"),
        ),
        sa.ForeignKeyConstraint(["trainer_id"], ["trainers.id"], ondelete="CASCADE",
                                name=op.f("fk_trainer_notifications_trainer_id_trainers")),
        sa.ForeignKeyConstraint(["user_id"], ["telegram_users.id"], ondelete="CASCADE",
                                name=op.f("fk_trainer_notifications_user_id_telegram_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trainer_notifications")),
        sa.UniqueConstraint("ref_key", name=op.f("uq_trainer_notifications_ref_key")),
    )
    op.create_index("ix_trainer_notifications_due", "trainer_notifications", ["state", "not_before"])


def downgrade() -> None:
    op.drop_table("trainer_notifications")
    op.drop_index(op.f("ix_telegram_users_trainer_id"), table_name="telegram_users")
    op.drop_constraint(op.f("fk_telegram_users_trainer_id_trainers"), "telegram_users", type_="foreignkey")
    op.drop_column("telegram_users", "trainer_id")
    op.drop_table("trainers")
