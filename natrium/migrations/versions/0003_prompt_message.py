"""user_profiles.prompt_message_id: id сообщения с открытым вопросом онбординга/настроек

Этап 02, доработка.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-08 12:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0003'
down_revision: Union[str, None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('user_profiles', sa.Column('prompt_message_id', sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column('user_profiles', 'prompt_message_id')
