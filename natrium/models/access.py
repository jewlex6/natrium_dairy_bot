"""Периоды доступа. Каждая выдача — отдельная строка, история не переписывается."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base

ACCESS_KINDS = ("grant", "extend", "renew")


class AccessPeriod(Base):
    """Период [starts_at, ends_at).

    kind: grant — первая выдача; extend — продление активного (начинается с конца текущего);
    renew — возобновление истёкшего (с момента выдачи).
    request_key — ключ идемпотентности из формы: повтор с тем же ключом не создаёт второй период.
    """

    __tablename__ = "access_periods"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="positive_length"),
        CheckConstraint("days BETWEEN 1 AND 365", name="days_range"),
        CheckConstraint("kind IN ('grant', 'extend', 'renew')", name="kind"),
        Index("ix_access_periods_user_ends", "user_id", "ends_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    request_key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    granted_by_admin_id: Mapped[int | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
