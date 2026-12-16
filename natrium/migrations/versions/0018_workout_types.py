"""Тип тренировки в отметке и шаг выбора варианта.

Revision ID: 0018
Revises: 0017

Перед откатом завершите выбор вариантов и выведите типизированные
назначения из действующей программы. Откат удаляет типы исторических
отметок. Итоги закрытых недель, ответы и начисления сохраняются.
Выбранные варианты продолжают использовать материализованные поля снимка.
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

_STEPS = "'frequency', 'days', 'params', 'prep', 'done'"
_STEP_CHECK = "ck_assignments_setup_step"
_TYPE_CHECK = "ck_checklist_lines_workout_type"


def _replace_setup_check(steps: str) -> None:
    op.drop_constraint(op.f(_STEP_CHECK), "assignments", type_="check")
    op.create_check_constraint(op.f(_STEP_CHECK), "assignments", f"setup_step IS NULL OR setup_step IN ({steps})")


def upgrade() -> None:
    _replace_setup_check(f"'variant', {_STEPS}")
    op.add_column("checklist_lines", sa.Column("workout_type", sa.String(8), nullable=True))
    op.create_check_constraint(
        op.f(_TYPE_CHECK), "checklist_lines",
        "workout_type IS NULL OR (workout_type IN ('strength', 'other') AND answer IS NOT NULL AND answer = 'done')",
    )


def downgrade() -> None:
    # Блокируем записи до проверки и смены ограничений в той же транзакции.
    op.execute("LOCK TABLE assignments, checklist_lines IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM assignments
                WHERE setup_step = 'variant'
                   OR (status <> 'closed' AND level_snapshot @> '{"composition_version": 1}')
            ) THEN
                RAISE EXCEPTION '0018 downgrade requires resolving variant steps and live typed assignments';
            END IF;
        END $$;
    """)
    _replace_setup_check(_STEPS)
    op.drop_constraint(op.f(_TYPE_CHECK), "checklist_lines", type_="check")
    op.drop_column("checklist_lines", "workout_type")
