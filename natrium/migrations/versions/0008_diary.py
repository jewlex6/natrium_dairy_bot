"""Таблицы дневника, целей, черновиков и технического лимита."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def create_table(name: str, *columns: sa.Column, key: tuple[str, ...] = ()) -> None:
    op.create_table(
        name,
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"],
            name=op.f(f"fk_{name}_user_id_telegram_users"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", *key, name=op.f(f"pk_{name}")),
    )


def upgrade() -> None:
    create_table("diary_entries", sa.Column("id", sa.Uuid(), nullable=False),
                 sa.Column("data", JSONB(), nullable=False), key=("id",))
    create_table("diary_goals", sa.Column("data", JSONB(), nullable=False))
    create_table("diary_drafts", sa.Column("data", JSONB(), nullable=False),
                 sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    create_table("diary_analysis_usage", sa.Column("day", sa.Date(), nullable=False),
                 sa.Column("count", sa.Integer(), nullable=False), key=("day",))


def downgrade() -> None:
    op.drop_table("diary_analysis_usage")
    op.drop_table("diary_drafts")
    op.drop_table("diary_goals")
    op.drop_table("diary_entries")
