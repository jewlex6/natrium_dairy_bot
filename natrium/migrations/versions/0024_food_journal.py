"""Личный дневник питания без AI."""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "food_journal_entries",
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("message_id", sa.BigInteger(), primary_key=True),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("file_id", sa.Text()),
        sa.Column("body", sa.Text()),
        sa.CheckConstraint("file_id IS NOT NULL OR body IS NOT NULL", name=op.f("ck_food_journal_entries_has_content")),
    )


def downgrade() -> None:
    op.drop_table("food_journal_entries")
