"""Анкета и история целей питания."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "nutrition_profiles",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"],
            name=op.f("fk_nutrition_profiles_user_id_telegram_users"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_nutrition_profiles")),
    )
    op.create_table(
        "nutrition_goal_versions",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("method", sa.String(64), nullable=True),
        sa.Column("profile_version", sa.Integer(), nullable=True),
        sa.Column("data", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"],
            name=op.f("fk_nutrition_goal_versions_user_id_telegram_users"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "version", name=op.f("pk_nutrition_goal_versions")),
    )
    op.execute(
        "INSERT INTO nutrition_goal_versions (user_id, version, effective_date, source, data) "
        "SELECT user_id, 1, DATE '0001-01-01', 'manual', data FROM diary_goals"
    )


def downgrade() -> None:
    op.drop_table("nutrition_goal_versions")
    op.drop_table("nutrition_profiles")
