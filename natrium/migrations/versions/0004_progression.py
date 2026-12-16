"""progression: личные недели, переходы уровней, предложения, мини-челленджи, очередь сообщений

Этап 03.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-08 15:48:18.129017
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0004'
down_revision: Union[str, None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('mini_challenges',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('key', sa.String(length=32), nullable=False),
    sa.Column('position', sa.SmallInteger(), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('seed_snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('position >= 1', name=op.f('ck_mini_challenges_position_positive')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_mini_challenges')),
    sa.UniqueConstraint('key', name=op.f('uq_mini_challenges_key')),
    sa.UniqueConstraint('position', name=op.f('uq_mini_challenges_position'))
    )
    op.create_table('bot_outbox',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('chat_id', sa.BigInteger(), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('ref_key', sa.String(length=96), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('reply_markup', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('not_before', sa.DateTime(timezone=True), nullable=False),
    sa.Column('state', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('message_id', sa.BigInteger(), nullable=True),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("state IN ('pending', 'sending', 'sent', 'uncertain', 'failed')", name=op.f('ck_bot_outbox_state')),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_bot_outbox_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_bot_outbox')),
    sa.UniqueConstraint('ref_key', name=op.f('uq_bot_outbox_ref_key'))
    )
    op.create_index('ix_bot_outbox_due', 'bot_outbox', ['state', 'not_before'], unique=False)
    op.create_table('challenge_completions',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('program_week', sa.SmallInteger(), nullable=False),
    sa.Column('challenge_position', sa.SmallInteger(), nullable=False),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_challenge_completions_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_challenge_completions')),
    sa.UniqueConstraint('user_id', 'program_week', name='uq_challenge_completions_user_week')
    )
    op.create_table('program_weeks',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('program_week', sa.SmallInteger(), nullable=False),
    sa.Column('stage', sa.SmallInteger(), nullable=False),
    sa.Column('first_report_date', sa.Date(), nullable=False),
    sa.Column('last_report_date', sa.Date(), nullable=False),
    sa.Column('days', sa.SmallInteger(), nullable=False),
    sa.Column('completed_days', sa.SmallInteger(), nullable=False),
    sa.Column('challenge_position', sa.SmallInteger(), nullable=False),
    sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_program_weeks_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_program_weeks')),
    sa.UniqueConstraint('user_id', 'program_week', name='uq_program_weeks_user_week')
    )
    op.create_table('direction_weeks',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('program_week', sa.SmallInteger(), nullable=False),
    sa.Column('direction_code', sa.String(length=16), nullable=False),
    sa.Column('assignment_id', sa.BigInteger(), nullable=False),
    sa.Column('level_key', sa.String(length=64), nullable=False),
    sa.Column('level_position', sa.SmallInteger(), nullable=False),
    sa.Column('per_week', sa.SmallInteger(), nullable=False),
    sa.Column('target', sa.SmallInteger(), nullable=False),
    sa.Column('plan_b', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('accelerated', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('is_return', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('done', sa.SmallInteger(), nullable=True),
    sa.Column('success', sa.Boolean(), nullable=True),
    sa.Column('at_target', sa.Boolean(), nullable=True),
    sa.Column('streak', sa.SmallInteger(), nullable=True),
    sa.Column('low_streak', sa.SmallInteger(), nullable=True),
    sa.Column('plan_b_streak', sa.SmallInteger(), nullable=True),
    sa.Column('outcome', sa.String(length=24), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id'], name=op.f('fk_direction_weeks_assignment_id_assignments'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['direction_code'], ['directions.code'], name=op.f('fk_direction_weeks_direction_code_directions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_direction_weeks_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_direction_weeks')),
    sa.UniqueConstraint('user_id', 'program_week', 'direction_code', name='uq_direction_weeks_user_week_direction')
    )
    op.create_index('ix_direction_weeks_assignment', 'direction_weeks', ['assignment_id'], unique=False)
    op.create_table('habit_checks',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('assignment_id', sa.BigInteger(), nullable=False),
    sa.Column('program_week', sa.SmallInteger(), nullable=False),
    sa.Column('answer', sa.String(length=16), nullable=True),
    sa.Column('asked_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('answered_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("answer IS NULL OR answer IN ('yes', 'sometimes', 'no')", name=op.f('ck_habit_checks_answer')),
    sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id'], name=op.f('fk_habit_checks_assignment_id_assignments'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_habit_checks_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_habit_checks')),
    sa.UniqueConstraint('assignment_id', 'program_week', name='uq_habit_checks_assignment_week')
    )
    op.create_index(op.f('ix_habit_checks_user_id'), 'habit_checks', ['user_id'], unique=False)
    op.create_table('progress_offers',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('assignment_id', sa.BigInteger(), nullable=False),
    sa.Column('direction_code', sa.String(length=16), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('source_week', sa.SmallInteger(), nullable=False),
    sa.Column('options', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'open'"), nullable=False),
    sa.Column('answer', sa.String(length=16), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('answered_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("kind IN ('raise_frequency', 'low_performance', 'accelerated_failed', 'plan_b_return', 'habit_slipping')", name=op.f('ck_progress_offers_kind')),
    sa.CheckConstraint("status IN ('open', 'answered', 'expired')", name=op.f('ck_progress_offers_status')),
    sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id'], name=op.f('fk_progress_offers_assignment_id_assignments'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['direction_code'], ['directions.code'], name=op.f('fk_progress_offers_direction_code_directions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_progress_offers_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_progress_offers')),
    sa.UniqueConstraint('assignment_id', 'kind', 'source_week', name='uq_progress_offers_assignment_kind_week')
    )
    op.create_index(op.f('ix_progress_offers_user_id'), 'progress_offers', ['user_id'], unique=False)
    op.add_column('assignments', sa.Column('accelerated', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    # Назначения этапа 02 уже активны: ускорение «Уже делаю это» должно действовать и после обновления.
    op.execute("UPDATE assignments SET accelerated = already_doing WHERE status = 'active'")
    op.add_column('assignments', sa.Column('checkpoint_week', sa.SmallInteger(), nullable=True))
    op.add_column('assignments', sa.Column('ended_week', sa.SmallInteger(), nullable=True))
    op.add_column('assignments', sa.Column('close_reason', sa.String(length=16), nullable=True))
    op.add_column('assignments', sa.Column('closes_at_week', sa.SmallInteger(), nullable=True))
    op.add_column('assignments', sa.Column('pending_close_reason', sa.String(length=16), nullable=True))
    op.add_column('assignments', sa.Column('resume_week', sa.SmallInteger(), nullable=True))
    op.add_column('assignments', sa.Column('return_of_assignment_id', sa.BigInteger(), nullable=True))
    op.add_column('assignments', sa.Column('pending_terms', postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.drop_index('uq_assignments_setup_direction', table_name='assignments', postgresql_where=sa.text("status = 'setup'"))
    op.create_index('uq_assignments_deferred_direction', 'assignments', ['user_id', 'direction_code'], unique=True, postgresql_where=sa.text("status = 'deferred'"))
    op.create_index('uq_assignments_next_direction', 'assignments', ['user_id', 'direction_code'], unique=True, postgresql_where=sa.text("status IN ('setup', 'scheduled')"))
    op.create_foreign_key(op.f('fk_assignments_return_of_assignment_id_assignments'), 'assignments', 'assignments', ['return_of_assignment_id'], ['id'], ondelete='SET NULL')

    op.drop_constraint(op.f('ck_assignments_status'), 'assignments', type_='check')
    op.create_check_constraint(op.f('ck_assignments_status'), 'assignments',
                               "status IN ('setup', 'scheduled', 'active', 'deferred', 'closed')")
    op.create_check_constraint(op.f('ck_assignments_close_reason'), 'assignments',
                               "close_reason IS NULL OR close_reason IN ('replaced', 'consolidated', 'superseded', 'reconsolidated')")
    op.drop_constraint(op.f('ck_user_events_kind'), 'user_events', type_='check')
    op.create_check_constraint(op.f('ck_user_events_kind'), 'user_events',
                               "kind IN ('onboarding_completed', 'assignment_activated', 'already_doing', 'prep_step_done', 'line_answered', 'weekly_postponed', 'checklist_completed', 'checklist_closed', 'week_closed', 'week_goal_met', 'perfect_week', 'checkpoint_reached', 'level_scheduled', 'assignment_closed', 'frequency_changed', 'plan_b_started', 'plan_b_finished', 'accelerated_dropped', 'habit_check_answered', 'habit_returned', 'habit_reconsolidated', 'advanced_unlocked', 'direction_main_completed', 'direction_completed', 'program_completed', 'challenge_completed', 'stage_completed')")


def downgrade() -> None:
    op.execute("DELETE FROM user_events WHERE kind NOT IN ('onboarding_completed', 'assignment_activated', 'already_doing', 'prep_step_done', 'line_answered', 'weekly_postponed', 'checklist_completed', 'checklist_closed')")
    op.drop_constraint(op.f('ck_user_events_kind'), 'user_events', type_='check')
    op.create_check_constraint(op.f('ck_user_events_kind'), 'user_events',
                               "kind IN ('onboarding_completed', 'assignment_activated', 'already_doing', 'prep_step_done', 'line_answered', 'weekly_postponed', 'checklist_completed', 'checklist_closed')")
    op.execute("DELETE FROM assignments WHERE status IN ('scheduled', 'deferred')")
    op.drop_constraint(op.f('ck_assignments_close_reason'), 'assignments', type_='check')
    op.drop_constraint(op.f('ck_assignments_status'), 'assignments', type_='check')
    op.create_check_constraint(op.f('ck_assignments_status'), 'assignments', "status IN ('setup', 'active', 'closed')")
    op.drop_constraint(op.f('fk_assignments_return_of_assignment_id_assignments'), 'assignments', type_='foreignkey')
    op.drop_index('uq_assignments_next_direction', table_name='assignments', postgresql_where=sa.text("status IN ('setup', 'scheduled')"))
    op.drop_index('uq_assignments_deferred_direction', table_name='assignments', postgresql_where=sa.text("status = 'deferred'"))
    op.create_index('uq_assignments_setup_direction', 'assignments', ['user_id', 'direction_code'], unique=True, postgresql_where=sa.text("status = 'setup'"))
    op.drop_column('assignments', 'pending_terms')
    op.drop_column('assignments', 'return_of_assignment_id')
    op.drop_column('assignments', 'resume_week')
    op.drop_column('assignments', 'pending_close_reason')
    op.drop_column('assignments', 'closes_at_week')
    op.drop_column('assignments', 'close_reason')
    op.drop_column('assignments', 'ended_week')
    op.drop_column('assignments', 'checkpoint_week')
    op.drop_column('assignments', 'accelerated')
    op.drop_index(op.f('ix_progress_offers_user_id'), table_name='progress_offers')
    op.drop_table('progress_offers')
    op.drop_index(op.f('ix_habit_checks_user_id'), table_name='habit_checks')
    op.drop_table('habit_checks')
    op.drop_index('ix_direction_weeks_assignment', table_name='direction_weeks')
    op.drop_table('direction_weeks')
    op.drop_table('program_weeks')
    op.drop_table('challenge_completions')
    op.drop_index('ix_bot_outbox_due', table_name='bot_outbox')
    op.drop_table('bot_outbox')
    op.drop_table('mini_challenges')
