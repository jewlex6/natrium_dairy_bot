"""demo: состояние демо-учеников

Этап 06.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-09 15:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0007'
down_revision: Union[str, None] = '0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'demo_states',
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('scenario', sa.String(length=32), nullable=True),
        sa.Column('prepared_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_day_requested_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_note', sa.Text(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['telegram_users.id'], name=op.f('fk_demo_states_user_id_telegram_users'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('user_id', name=op.f('pk_demo_states')),
    )


def downgrade() -> None:
    op.drop_table('demo_states')
