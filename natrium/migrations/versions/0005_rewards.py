"""rewards: серия, очки, достижения, похвала, карточки контента, опрос этапа, эффекты и вложения outbox

Этап 04.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-09 10:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0005'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_EVENT_KINDS = "'onboarding_completed', 'assignment_activated', 'already_doing', 'prep_step_done', 'line_answered', 'weekly_postponed', 'checklist_completed', 'checklist_closed', 'week_closed', 'week_goal_met', 'perfect_week', 'checkpoint_reached', 'level_scheduled', 'assignment_closed', 'frequency_changed', 'plan_b_started', 'plan_b_finished', 'accelerated_dropped', 'habit_check_answered', 'habit_returned', 'habit_reconsolidated', 'advanced_unlocked', 'direction_main_completed', 'direction_completed', 'program_completed', 'challenge_completed', 'stage_completed'"
NEW_EVENT_KINDS = OLD_EVENT_KINDS + ", 'streak_milestone', 'freeze_awarded', 'freeze_used', 'status_reached', 'achievement_unlocked', 'comeback', 'survey_completed', 'content_queued'"


def _now():
    return sa.text('now()')


def upgrade() -> None:
    op.create_table('user_rewards',
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('points', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('streak', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('best_streak', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('freezes', sa.SmallInteger(), server_default=sa.text('1'), nullable=False),
    sa.Column('settled_day_index', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('last_report_date', sa.Date(), nullable=True),
    sa.Column('run_start_checklist_id', sa.BigInteger(), nullable=True),
    sa.Column('missed_run', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('filled_run', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('honest_run', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('comeback_armed', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('status_key', sa.String(length=16), server_default=sa.text("'start'"), nullable=False),
    sa.Column('last_praise', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
    sa.CheckConstraint('freezes BETWEEN 0 AND 2', name=op.f('ck_user_rewards_freezes_range')),
    sa.CheckConstraint('points >= 0', name=op.f('ck_user_rewards_points_nonneg')),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_user_rewards_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('user_id', name=op.f('pk_user_rewards'))
    )
    op.create_table('streak_days',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('checklist_id', sa.BigInteger(), nullable=False),
    sa.Column('program_day_index', sa.Integer(), nullable=False),
    sa.Column('report_date', sa.Date(), nullable=False),
    sa.Column('status', sa.String(length=8), nullable=False),
    sa.Column('streak_after', sa.Integer(), nullable=False),
    sa.Column('freezes_after', sa.SmallInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
    sa.CheckConstraint("status IN ('filled', 'frozen', 'broken', 'empty')", name=op.f('ck_streak_days_status')),
    sa.ForeignKeyConstraint(['checklist_id'], ['checklists.id'], name=op.f('fk_streak_days_checklist_id_checklists'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_streak_days_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_streak_days')),
    sa.UniqueConstraint('checklist_id', name=op.f('uq_streak_days_checklist_id'))
    )
    op.create_index('ix_streak_days_user_day', 'streak_days', ['user_id', 'program_day_index'], unique=False)
    op.create_table('points_ledger',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('event_key', sa.String(length=128), nullable=False),
    sa.Column('reason', sa.String(length=16), nullable=False),
    sa.Column('points', sa.Integer(), nullable=False),
    sa.Column('report_date', sa.Date(), nullable=True),
    sa.Column('program_week', sa.SmallInteger(), nullable=True),
    sa.Column('checklist_id', sa.BigInteger(), nullable=True),
    sa.Column('line_id', sa.BigInteger(), nullable=True),
    sa.Column('assignment_id', sa.BigInteger(), nullable=True),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("reason IN ('daily_done', 'weekly_done', 'checklist_filled', 'perfect_day', 'week_goal', 'prep_step', 'challenge', 'checkpoint', 'comeback')", name=op.f('ck_points_ledger_reason')),
    sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id'], name=op.f('fk_points_ledger_assignment_id_assignments'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['checklist_id'], ['checklists.id'], name=op.f('fk_points_ledger_checklist_id_checklists'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['line_id'], ['checklist_lines.id'], name=op.f('fk_points_ledger_line_id_checklist_lines'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_points_ledger_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_points_ledger')),
    sa.UniqueConstraint('event_key', name=op.f('uq_points_ledger_event_key'))
    )
    op.create_index('ix_points_ledger_user_created', 'points_ledger', ['user_id', 'created_at'], unique=False)
    op.create_table('user_achievements',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('achievement_key', sa.String(length=48), nullable=False),
    sa.Column('unlocked_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('source_key', sa.String(length=128), nullable=False),
    sa.Column('context', sa.String(length=64), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_user_achievements_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_user_achievements')),
    sa.UniqueConstraint('user_id', 'achievement_key', name='uq_user_achievements_user_key')
    )
    op.create_table('praise_phrases',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('set_key', sa.String(length=16), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('position', sa.SmallInteger(), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('seed_snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.CheckConstraint("set_key IN ('done', 'not_today', 'perfect_day', 'week_goal', 'raise_frequency', 'checkpoint')", name=op.f('ck_praise_phrases_set_key')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_praise_phrases')),
    sa.UniqueConstraint('set_key', 'position', name='uq_praise_phrases_set_key_position')
    )
    op.create_table('content_deliveries',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('assignment_id', sa.BigInteger(), nullable=False),
    sa.Column('role', sa.String(length=8), nullable=False),
    sa.Column('day', sa.SmallInteger(), nullable=False),
    sa.Column('program_day_index', sa.Integer(), nullable=False),
    sa.Column('state', sa.String(length=8), server_default=sa.text("'queued'"), nullable=False),
    sa.Column('outbox_id', sa.BigInteger(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
    sa.CheckConstraint("role IN ('why', 'how', 'deep')", name=op.f('ck_content_deliveries_role')),
    sa.CheckConstraint("state IN ('queued', 'skipped')", name=op.f('ck_content_deliveries_state')),
    sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id'], name=op.f('fk_content_deliveries_assignment_id_assignments'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_content_deliveries_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_content_deliveries')),
    sa.UniqueConstraint('assignment_id', 'role', name='uq_content_deliveries_assignment_role')
    )
    op.create_index(op.f('ix_content_deliveries_user_id'), 'content_deliveries', ['user_id'], unique=False)
    op.create_table('surveys',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('stage', sa.SmallInteger(), nullable=False),
    sa.Column('status', sa.String(length=12), server_default=sa.text("'open'"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('open', 'completed')", name=op.f('ck_surveys_status')),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_surveys_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_surveys')),
    sa.UniqueConstraint('user_id', 'stage', name='uq_surveys_user_stage')
    )
    op.create_table('survey_answers',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('survey_id', sa.BigInteger(), nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('question_key', sa.String(length=32), nullable=False),
    sa.Column('answer', sa.String(length=32), nullable=False),
    sa.Column('answered_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['survey_id'], ['surveys.id'], name=op.f('fk_survey_answers_survey_id_surveys'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_survey_answers_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_survey_answers')),
    sa.UniqueConstraint('survey_id', 'question_key', name='uq_survey_answers_survey_question')
    )
    op.add_column('bot_outbox', sa.Column('effect_id', sa.String(length=32), nullable=True))
    op.add_column('bot_outbox', sa.Column('media', sa.String(length=16), nullable=True))
    op.add_column('bot_outbox', sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.create_check_constraint(op.f('ck_bot_outbox_media'), 'bot_outbox', "media IS NULL OR media IN ('photo', 'copy')")
    op.drop_constraint(op.f('ck_user_events_kind'), 'user_events', type_='check')
    op.create_check_constraint(op.f('ck_user_events_kind'), 'user_events', f"kind IN ({NEW_EVENT_KINDS})")


def downgrade() -> None:
    op.execute("DELETE FROM user_events WHERE kind IN ('streak_milestone', 'freeze_awarded', 'freeze_used', 'status_reached', 'achievement_unlocked', 'comeback', 'survey_completed', 'content_queued')")
    op.drop_constraint(op.f('ck_user_events_kind'), 'user_events', type_='check')
    op.create_check_constraint(op.f('ck_user_events_kind'), 'user_events', f"kind IN ({OLD_EVENT_KINDS})")
    op.drop_constraint(op.f('ck_bot_outbox_media'), 'bot_outbox', type_='check')
    op.drop_column('bot_outbox', 'payload')
    op.drop_column('bot_outbox', 'media')
    op.drop_column('bot_outbox', 'effect_id')
    op.drop_table('survey_answers')
    op.drop_table('surveys')
    op.drop_index(op.f('ix_content_deliveries_user_id'), table_name='content_deliveries')
    op.drop_table('content_deliveries')
    op.drop_table('praise_phrases')
    op.drop_table('user_achievements')
    op.drop_index('ix_points_ledger_user_created', table_name='points_ledger')
    op.drop_table('points_ledger')
    op.drop_index('ix_streak_days_user_day', table_name='streak_days')
    op.drop_table('streak_days')
    op.drop_table('user_rewards')
