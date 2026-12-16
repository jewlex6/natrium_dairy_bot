"""Подписка на вечерний отчёт о питании."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "nutrition_report_settings",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("delivery_time", sa.Time(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_nutrition_report_settings")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["telegram_users.id"],
            name=op.f("fk_nutrition_report_settings_user_id_telegram_users"), ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "delivery_time >= TIME '08:00' AND delivery_time < TIME '23:00' "
            "AND EXTRACT(SECOND FROM delivery_time) = 0",
            name=op.f("ck_nutrition_report_settings_delivery_time"),
        ),
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM bot_outbox WHERE kind = 'nutrition_report'"))
    op.drop_table("nutrition_report_settings")
