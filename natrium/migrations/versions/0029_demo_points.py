"""Причина журнала очков: сумма, заданная администратором в демо-режиме."""

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

REASONS = (
    "'daily_done', 'weekly_done', 'checklist_filled', 'perfect_day', 'week_goal', 'prep_step', 'challenge', "
    "'checkpoint', 'comeback', 'freeze_purchase'"
)


def _set_reasons(reasons: str) -> None:
    op.drop_constraint(op.f("ck_points_ledger_reason"), "points_ledger", type_="check")
    op.create_check_constraint(op.f("ck_points_ledger_reason"), "points_ledger", f"reason IN ({reasons})")


def upgrade() -> None:
    _set_reasons(f"{REASONS}, 'demo_adjust'")


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM points_ledger WHERE reason = 'demo_adjust') THEN
                RAISE EXCEPTION '0029 downgrade requires a ledger without demo adjustments';
            END IF;
        END $$;
    """)
    _set_reasons(REASONS)
