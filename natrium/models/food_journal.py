"""Личный дневник питания без расчётов и AI."""

from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base


class FoodJournalEntry(Base):
    __tablename__ = "food_journal_entries"
    __table_args__ = (
        CheckConstraint("cardinality(photo_ids) > 0 OR body IS NOT NULL", name="has_content"),
        CheckConstraint("meal IS NULL OR meal IN ('breakfast', 'lunch', 'dinner', 'snack')", name="meal"),
        CheckConstraint("cardinality(photo_ids) = cardinality(photo_message_ids)", name="photo_messages"),
        Index("ix_food_journal_entries_user_date", "user_id", "report_date"),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True,
    )
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # сообщение, с которого началась запись
    report_date: Mapped[date] = mapped_column(Date)
    eaten_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    meal: Mapped[str | None] = mapped_column(String(16))  # None — приём не выбран
    media_group_id: Mapped[str | None] = mapped_column(Text)
    photo_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    photo_message_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default=text("'{}'"))
    body: Mapped[str | None] = mapped_column(Text)
