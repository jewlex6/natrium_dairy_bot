"""Данные дневника и счётчик запросов к AI."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger, CheckConstraint, Date, DateTime, Float, ForeignKey, ForeignKeyConstraint,
    Index, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base


class SavedDish(Base):
    __tablename__ = "saved_dishes"
    __table_args__ = (CheckConstraint("version >= 1", name="positive_version"),)

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str]
    version: Mapped[int] = mapped_column(BigInteger)
    items: Mapped[list[dict]] = mapped_column(JSONB)


class DiaryEntry(Base):
    __tablename__ = "diary_entries"
    __table_args__ = (
        CheckConstraint("revision >= 1", name="positive_revision"),
        Index("ix_diary_entries_user_id_report_date_id", "user_id", "report_date", "id"),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    data: Mapped[dict] = mapped_column(JSONB)
    report_date: Mapped[date] = mapped_column(Date)
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class DiaryEntryItem(Base):
    __tablename__ = "diary_entry_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "entry_id"], ["diary_entries.user_id", "diary_entries.id"], ondelete="CASCADE",
        ),
        UniqueConstraint("user_id", "entry_id", "position"),
        CheckConstraint("position >= 0 AND position < 15", name="valid_position"),
        CheckConstraint("grams > 0 AND grams <= 100000", name="valid_grams"),
        CheckConstraint("source IN ('manual', 'ai', 'legacy', 'label', 'reference')", name="valid_source"),
    )

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    entry_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    position: Mapped[int]
    name: Mapped[str]
    grams: Mapped[float] = mapped_column(Float(53))
    per100: Mapped[dict] = mapped_column(JSONB)
    source: Mapped[str]
    estimated: Mapped[bool]


class DiaryGoals(Base):
    __tablename__ = "diary_goals"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    data: Mapped[dict] = mapped_column(JSONB)


class DiaryDraft(Base):
    """Навигация чата."""

    __tablename__ = "diary_drafts"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    data: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class NutritionDraft(Base):
    __tablename__ = "nutrition_drafts"
    __table_args__ = (CheckConstraint("version >= 1", name="positive_version"),)

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[UUID]
    version: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    entry: Mapped[dict] = mapped_column(JSONB)
    original_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NutritionDraftOperation(Base):
    __tablename__ = "nutrition_draft_operations"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    operation_id: Mapped[UUID] = mapped_column(primary_key=True)
    draft_id: Mapped[UUID]
    fingerprint: Mapped[str]


class NutritionDraftReceipt(Base):
    __tablename__ = "nutrition_draft_receipts"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    draft_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger)
    entry_id: Mapped[UUID]


class DiaryAnalysisUsage(Base):
    __tablename__ = "diary_analysis_usage"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int]


class DiaryAnalysisOperation(Base):
    __tablename__ = "diary_analysis_operations"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    operation_id: Mapped[UUID] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
