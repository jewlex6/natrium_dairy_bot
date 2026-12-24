"""Покупка заморозок и накопленные расходы."""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

REASONS = "'daily_done', 'weekly_done', 'checklist_filled', 'perfect_day', 'week_goal', 'prep_step', 'challenge', 'checkpoint', 'comeback'"


def upgrade() -> None:
    op.add_column("user_rewards", sa.Column("spent_points", sa.Integer(), nullable=False, server_default=sa.text("0")))
    op.create_check_constraint(op.f("ck_user_rewards_spent_points_nonneg"), "user_rewards", "spent_points >= 0")
    op.drop_constraint(op.f("ck_points_ledger_reason"), "points_ledger", type_="check")
    op.create_check_constraint(op.f("ck_points_ledger_reason"), "points_ledger",
                               f"reason IN ({REASONS}, 'freeze_purchase')")


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM points_ledger WHERE reason = 'freeze_purchase')
                OR EXISTS (SELECT 1 FROM user_rewards WHERE spent_points <> 0) THEN
                RAISE EXCEPTION '0022 downgrade requires an unused freeze purchase ledger';
            END IF;
        END $$;
    """)
    op.drop_constraint(op.f("ck_points_ledger_reason"), "points_ledger", type_="check")
    op.create_check_constraint(op.f("ck_points_ledger_reason"), "points_ledger", f"reason IN ({REASONS})")
    op.drop_constraint(op.f("ck_user_rewards_spent_points_nonneg"), "user_rewards", type_="check")
    op.drop_column("user_rewards", "spent_points")
