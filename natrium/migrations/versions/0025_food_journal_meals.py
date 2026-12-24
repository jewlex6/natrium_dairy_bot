"""Дневник питания: время записи, приём пищи и несколько фото (альбом)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

TABLE = "food_journal_entries"
MEALS = "meal IS NULL OR meal IN ('breakfast', 'lunch', 'dinner', 'snack')"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("eaten_at", sa.DateTime(timezone=True)))
    op.add_column(TABLE, sa.Column("meal", sa.String(16)))
    op.add_column(TABLE, sa.Column("media_group_id", sa.Text()))
    op.add_column(TABLE, sa.Column("photo_ids", postgresql.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'")))
    # Сообщение каждого фото: апдейты альбома приходят вразнобой, порядок восстанавливается по нему.
    op.add_column(TABLE, sa.Column("photo_message_ids", postgresql.ARRAY(sa.BigInteger()), nullable=False,
                                   server_default=sa.text("'{}'")))
    # Старые записи не хранили времени: полдень отчётного дня по поясу профиля.
    op.execute(
        "UPDATE food_journal_entries AS e SET eaten_at = (e.report_date + time '12:00') AT TIME ZONE "
        "coalesce((SELECT p.timezone FROM user_profiles p WHERE p.user_id = e.user_id), 'Europe/Moscow')"
    )
    op.execute("UPDATE food_journal_entries SET photo_ids = ARRAY[file_id], photo_message_ids = ARRAY[message_id] WHERE file_id IS NOT NULL")
    op.alter_column(TABLE, "eaten_at", nullable=False)
    op.drop_constraint(op.f("ck_food_journal_entries_has_content"), TABLE, type_="check")
    op.drop_column(TABLE, "file_id")
    op.create_check_constraint(
        op.f("ck_food_journal_entries_has_content"), TABLE, "cardinality(photo_ids) > 0 OR body IS NOT NULL",
    )
    op.create_check_constraint(op.f("ck_food_journal_entries_meal"), TABLE, MEALS)
    op.create_check_constraint(
        op.f("ck_food_journal_entries_photo_messages"), TABLE, "cardinality(photo_ids) = cardinality(photo_message_ids)",
    )
    op.create_index("ix_food_journal_entries_user_date", TABLE, ["user_id", "report_date"])


def downgrade() -> None:
    op.add_column(TABLE, sa.Column("file_id", sa.Text()))
    op.execute("UPDATE food_journal_entries SET file_id = photo_ids[1]")
    op.drop_index("ix_food_journal_entries_user_date", table_name=TABLE)
    op.drop_constraint(op.f("ck_food_journal_entries_photo_messages"), TABLE, type_="check")
    op.drop_constraint(op.f("ck_food_journal_entries_meal"), TABLE, type_="check")
    op.drop_constraint(op.f("ck_food_journal_entries_has_content"), TABLE, type_="check")
    for name in ("photo_message_ids", "photo_ids", "media_group_id", "meal", "eaten_at"):
        op.drop_column(TABLE, name)
    op.create_check_constraint(
        op.f("ck_food_journal_entries_has_content"), TABLE, "file_id IS NOT NULL OR body IS NOT NULL",
    )
