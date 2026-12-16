"""Анкета и версии нормы питания."""

from datetime import date
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base


class NutritionProfile(Base):
    __tablename__ = "nutrition_profiles"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int]
    data: Mapped[dict] = mapped_column(JSONB)


class NutritionGoalVersion(Base):
    __tablename__ = "nutrition_goal_versions"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(primary_key=True)
    effective_date: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(10))
    method: Mapped[str | None] = mapped_column(String(64))
    profile_version: Mapped[int | None]
    data: Mapped[dict] = mapped_column(JSONB)
    activity_context: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class ActivityEntry(Base):
    __tablename__ = "activity_entries"
    __table_args__ = (
        CheckConstraint("version >= 1", name="positive_version"),
        CheckConstraint("(local_date IS NULL) = (data IS NULL)", name="date_with_data"),
        Index("ix_activity_entries_user_id_local_date", "user_id", "local_date"),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True,
    )
    source: Mapped[str] = mapped_column(String(16), primary_key=True, server_default="manual")
    id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger)
    local_date: Mapped[date | None] = mapped_column(Date)
    data: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
