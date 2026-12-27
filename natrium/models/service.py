"""Состояние службы бота и журнал простоев."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, SmallInteger, String, text
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base


class ServiceState(Base):
    """Одна строка (id = 1): последний исправный проход, замеченный сбой и удачная резервная копия."""

    __tablename__ = "service_state"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_reason: Mapped[str | None] = mapped_column(String(16))
    # Пишет deploy/backup.sh; NULL — копии не настроены.
    last_backup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ServiceOutage(Base):
    """Простой дольше 5 минут. ended_at = NULL — ещё идёт; открытый не больше одного."""

    __tablename__ = "service_outages"
    __table_args__ = (
        CheckConstraint("reason IN ('bot', 'telegram', 'scheduler')", name="reason"),
        CheckConstraint("ended_at >= started_at", name="period"),
        Index(
            "uq_service_outages_open", "ended_at", unique=True,
            postgresql_where=text("ended_at IS NULL"), postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(16))
