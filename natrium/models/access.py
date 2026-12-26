"""Периоды доступа ученика и контакт администратора, которому пишут за доступом."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, SmallInteger, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base


class AccessPeriod(Base):
    """Период [starts_at, ends_at); ends_at = NULL — бессрочно. Периоды одного человека не пересекаются.

    removed_at — доступ убран вручную (ends_at тогда равен моменту снятия).
    expiry_notified_at — окончание по дате уже обработано ботом.
    """

    __tablename__ = "access_periods"
    __table_args__ = (
        CheckConstraint("ends_at >= starts_at", name="ends_after_start"),
        Index("ix_access_periods_user_ends", "user_id", "ends_at"),
        Index("uq_access_periods_user_open", "user_id", unique=True, postgresql_where=text("ends_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    granted_by_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL")
    )
    removed_by_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL")
    )
    expiry_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ContactSettings(Base):
    """Одна строка (id = 1): username администратора без @."""

    __tablename__ = "contact_settings"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    admin_username: Mapped[str | None] = mapped_column(String(32))
