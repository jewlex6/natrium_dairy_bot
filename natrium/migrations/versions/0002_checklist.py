"""checklist: назначения, чек-листы, строки, журнал событий, поля онбординга

Этап 02.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07 16:10:14.573666
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0002'
down_revision: Union[str, None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('checklists',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('report_date', sa.Date(), nullable=False),
    sa.Column('mode', sa.String(length=32), nullable=False),
    sa.Column('timezone', sa.String(length=64), nullable=False),
    sa.Column('scheduled_for', sa.DateTime(timezone=True), nullable=False),
    sa.Column('deadline_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('program_day_index', sa.Integer(), nullable=False),
    sa.Column('program_week', sa.SmallInteger(), nullable=False),
    sa.Column('week_day', sa.SmallInteger(), nullable=False),
    sa.Column('delivery_state', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
    sa.Column('delivery_attempts', sa.SmallInteger(), server_default=sa.text('0'), nullable=False),
    sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('chat_id', sa.BigInteger(), nullable=False),
    sa.Column('message_id', sa.BigInteger(), nullable=True),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('reminder_state', sa.String(length=16), nullable=True),
    sa.Column('reminder_sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('summary_state', sa.String(length=16), nullable=True),
    sa.Column('summary_sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("delivery_state IN ('pending', 'sending', 'sent', 'uncertain', 'failed')", name=op.f('ck_checklists_delivery_state')),
    sa.CheckConstraint("reminder_state IS NULL OR reminder_state IN ('sending', 'sent', 'uncertain', 'failed', 'skipped')", name=op.f('ck_checklists_reminder_state')),
    sa.CheckConstraint("summary_state IS NULL OR summary_state IN ('sending', 'sent', 'uncertain', 'failed')", name=op.f('ck_checklists_summary_state')),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_checklists_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_checklists')),
    sa.UniqueConstraint('user_id', 'program_day_index', name='uq_checklists_user_program_day'),
    sa.UniqueConstraint('user_id', 'report_date', name='uq_checklists_user_report_date')
    )
    op.create_index('ix_checklists_delivery', 'checklists', ['delivery_state', 'next_attempt_at'], unique=False)
    op.create_index('ix_checklists_open_deadline', 'checklists', ['deadline_at'], unique=False, postgresql_where=sa.text('closed_at IS NULL'))
    op.create_table('assignments',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('direction_code', sa.String(length=16), nullable=False),
    sa.Column('level_id', sa.Integer(), nullable=False),
    sa.Column('level_snapshot', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('status', sa.String(length=16), server_default=sa.text("'setup'"), nullable=False),
    sa.Column('setup_step', sa.String(length=16), nullable=True),
    sa.Column('target_per_week', sa.SmallInteger(), nullable=True),
    sa.Column('personal_per_week', sa.SmallInteger(), nullable=True),
    sa.Column('planned_weekdays', postgresql.ARRAY(sa.SmallInteger()), nullable=True),
    sa.Column('already_doing', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('plan_b', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('params', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('starts_program_week', sa.SmallInteger(), server_default=sa.text('1'), nullable=False),
    sa.Column('prep_step_done_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('activated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("setup_step IS NULL OR setup_step IN ('frequency', 'days', 'params', 'prep', 'done')", name=op.f('ck_assignments_setup_step')),
    sa.CheckConstraint("status IN ('setup', 'active', 'closed')", name=op.f('ck_assignments_status')),
    sa.ForeignKeyConstraint(['direction_code'], ['directions.code'], name=op.f('fk_assignments_direction_code_directions'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['level_id'], ['levels.id'], name=op.f('fk_assignments_level_id_levels'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_assignments_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_assignments'))
    )
    op.create_index(op.f('ix_assignments_user_id'), 'assignments', ['user_id'], unique=False)
    op.create_index('uq_assignments_active_direction', 'assignments', ['user_id', 'direction_code'], unique=True, postgresql_where=sa.text("status = 'active'"))
    op.create_index('uq_assignments_setup_direction', 'assignments', ['user_id', 'direction_code'], unique=True, postgresql_where=sa.text("status = 'setup'"))
    op.create_table('checklist_lines',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('checklist_id', sa.BigInteger(), nullable=False),
    sa.Column('assignment_id', sa.BigInteger(), nullable=False),
    sa.Column('direction_code', sa.String(length=16), nullable=False),
    sa.Column('position', sa.SmallInteger(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('required', sa.Boolean(), nullable=False),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('night_ending_on', sa.Date(), nullable=True),
    sa.Column('answer', sa.String(length=16), nullable=True),
    sa.Column('answered_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('answered_by', sa.String(length=8), nullable=True),
    sa.Column('postponed_to', sa.Date(), nullable=True),
    sa.CheckConstraint("answer IS NULL OR answer IN ('done', 'not_today', 'postponed', 'failed', 'missed')", name=op.f('ck_checklist_lines_answer')),
    sa.CheckConstraint("answered_by IS NULL OR answered_by IN ('user', 'system')", name=op.f('ck_checklist_lines_answered_by')),
    sa.CheckConstraint("kind IN ('daily', 'weekly_planned', 'weekly_offplan')", name=op.f('ck_checklist_lines_kind')),
    sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id'], name=op.f('fk_checklist_lines_assignment_id_assignments'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['checklist_id'], ['checklists.id'], name=op.f('fk_checklist_lines_checklist_id_checklists'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['direction_code'], ['directions.code'], name=op.f('fk_checklist_lines_direction_code_directions'), ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_checklist_lines')),
    sa.UniqueConstraint('checklist_id', 'direction_code', name='uq_checklist_lines_checklist_direction')
    )
    op.create_index('ix_checklist_lines_assignment', 'checklist_lines', ['assignment_id'], unique=False)
    op.create_table('user_events',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.BigInteger(), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('event_key', sa.String(length=96), nullable=False),
    sa.Column('report_date', sa.Date(), nullable=True),
    sa.Column('assignment_id', sa.BigInteger(), nullable=True),
    sa.Column('checklist_id', sa.BigInteger(), nullable=True),
    sa.Column('line_id', sa.BigInteger(), nullable=True),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("kind IN ('onboarding_completed', 'assignment_activated', 'already_doing', 'prep_step_done', 'line_answered', 'weekly_postponed', 'checklist_completed', 'checklist_closed')", name=op.f('ck_user_events_kind')),
    sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id'], name=op.f('fk_user_events_assignment_id_assignments'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['checklist_id'], ['checklists.id'], name=op.f('fk_user_events_checklist_id_checklists'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['line_id'], ['checklist_lines.id'], name=op.f('fk_user_events_line_id_checklist_lines'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_user_events_user_id_telegram_users'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_user_events')),
    sa.UniqueConstraint('event_key', name=op.f('uq_user_events_event_key'))
    )
    op.create_index('ix_user_events_user_kind', 'user_events', ['user_id', 'kind'], unique=False)
    op.add_column('user_profiles', sa.Column('onboarding_step', sa.String(length=32), nullable=True))
    op.add_column('user_profiles', sa.Column('awaiting_input', sa.String(length=64), nullable=True))
    op.add_column('user_profiles', sa.Column('program_start_date', sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column('user_profiles', 'program_start_date')
    op.drop_column('user_profiles', 'awaiting_input')
    op.drop_column('user_profiles', 'onboarding_step')
    op.drop_index('ix_user_events_user_kind', table_name='user_events')
    op.drop_table('user_events')
    op.drop_index('ix_checklist_lines_assignment', table_name='checklist_lines')
    op.drop_table('checklist_lines')
    op.drop_index('uq_assignments_setup_direction', table_name='assignments', postgresql_where=sa.text("status = 'setup'"))
    op.drop_index('uq_assignments_active_direction', table_name='assignments', postgresql_where=sa.text("status = 'active'"))
    op.drop_index(op.f('ix_assignments_user_id'), table_name='assignments')
    op.drop_table('assignments')
    op.drop_index('ix_checklists_open_deadline', table_name='checklists', postgresql_where=sa.text('closed_at IS NULL'))
    op.drop_index('ix_checklists_delivery', table_name='checklists')
    op.drop_table('checklists')
