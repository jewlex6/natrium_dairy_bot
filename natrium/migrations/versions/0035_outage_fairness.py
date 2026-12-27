"""Сбой бота или Telegram не бьёт по ученикам: счётчик отправок очереди и выпавшие из зачёта дни."""

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bot_outbox", sa.Column("attempts", sa.SmallInteger(), server_default=sa.text("0"), nullable=False))
    op.add_column("checklists", sa.Column("excused_reason", sa.String(16)))
    op.create_check_constraint(
        op.f("ck_checklists_excused_reason"), "checklists",
        "excused_reason IS NULL OR excused_reason IN ('not_delivered', 'outage')",
    )
    op.add_column(
        "program_weeks", sa.Column("excused_days", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("program_weeks", "excused_days")
    op.drop_constraint(op.f("ck_checklists_excused_reason"), "checklists")
    op.drop_column("checklists", "excused_reason")
    op.drop_column("bot_outbox", "attempts")
