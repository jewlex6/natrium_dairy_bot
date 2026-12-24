"""Persist personal challenge selections."""
import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "challenge_selections",
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("program_week", sa.SmallInteger(), primary_key=True),
        sa.Column("challenge_position", sa.SmallInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("legacy", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.execute("""
        INSERT INTO challenge_selections (user_id, program_week, challenge_position, text, legacy)
        SELECT w.user_id, (w.summary->'challenge'->>'week')::smallint,
               (w.summary->'challenge'->>'position')::smallint, w.summary->'challenge'->>'text', true
        FROM program_weeks w WHERE w.summary->'challenge'->>'text' IS NOT NULL
        ON CONFLICT DO NOTHING
    """)
    op.execute("""
        INSERT INTO challenge_selections (user_id, program_week, challenge_position, text, legacy)
        SELECT c.user_id, c.program_week, c.challenge_position, m.text, true
        FROM challenge_completions c JOIN mini_challenges m ON m.position = c.challenge_position
        ON CONFLICT DO NOTHING
    """)
    op.execute("""
        INSERT INTO challenge_selections (user_id, program_week, challenge_position, text, legacy)
        SELECT DISTINCT c.user_id, c.program_week, m.position, m.text, true
        FROM checklists c JOIN mini_challenges m ON m.position = (c.program_week - 1) % 16 + 1
        ON CONFLICT DO NOTHING
    """)



def downgrade() -> None:
    op.drop_table("challenge_selections")
