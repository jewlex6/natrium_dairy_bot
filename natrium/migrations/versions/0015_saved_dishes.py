"""Пользовательские шаблоны с независимым снимком состава."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "saved_dishes",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("items", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "id", name=op.f("pk_saved_dishes")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"],
            name=op.f("fk_saved_dishes_user_id_telegram_users"), ondelete="CASCADE",
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_saved_dishes_positive_version")),
    )


def downgrade() -> None:
    op.drop_table("saved_dishes")
