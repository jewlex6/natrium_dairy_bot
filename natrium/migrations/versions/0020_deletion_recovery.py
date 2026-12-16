"""Поколения профилей и транзакционный журнал сбросов."""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("telegram_users", sa.Column(
        "recovery_id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()"),
    ))
    op.add_column("telegram_users", sa.Column(
        "profile_generation", sa.BigInteger(), nullable=False, server_default=sa.text("0"),
    ))
    op.create_unique_constraint(op.f("uq_telegram_users_recovery_id"), "telegram_users", ["recovery_id"])
    op.create_check_constraint(
        op.f("ck_telegram_users_profile_generation"), "telegram_users", "profile_generation >= 0",
    )
    op.create_table(
        "deletion_log_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("contour_id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column("position", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("exported_position", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("reconciled_nonce", sa.Uuid()),
        sa.Column("reconciled_digest", sa.String(64)),
        sa.CheckConstraint("id = 1", name=op.f("ck_deletion_log_state_singleton")),
        sa.CheckConstraint(
            "exported_position BETWEEN 0 AND position", name=op.f("ck_deletion_log_state_positions"),
        ),
        sa.CheckConstraint(
            "(reconciled_nonce IS NULL) = (reconciled_digest IS NULL)",
            name=op.f("ck_deletion_log_state_reconciliation"),
        ),
    )
    op.execute("INSERT INTO deletion_log_state (id) VALUES (1)")
    op.create_table(
        "deletion_events",
        sa.Column("position", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("event_id", sa.Uuid(), nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("position > 0", name=op.f("ck_deletion_events_position")),
        sa.CheckConstraint("generation >= 0", name=op.f("ck_deletion_events_generation")),
        sa.UniqueConstraint("owner_id", "generation"),
        sa.UniqueConstraint("event_id"),
    )


def downgrade() -> None:
    # Сброс идентификаторов лишит действующие копии связи с реестром.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM deletion_events)
               OR EXISTS (SELECT 1 FROM deletion_log_state WHERE reconciled_nonce IS NOT NULL) THEN
                RAISE EXCEPTION '0020 downgrade requires an unused deletion journal';
            END IF;
        END $$
    """)
    op.drop_table("deletion_events")
    op.drop_table("deletion_log_state")
    op.drop_column("telegram_users", "profile_generation")
    op.drop_column("telegram_users", "recovery_id")
