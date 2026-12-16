"""Настройки подписки на вечерний отчёт о питании."""

from datetime import datetime, time

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Time
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base


class NutritionReportSettings(Base):
    __tablename__ = "nutrition_report_settings"
    __table_args__ = (
        CheckConstraint(
            "delivery_time >= TIME '08:00' AND delivery_time < TIME '23:00' "
            "AND EXTRACT(SECOND FROM delivery_time) = 0",
            name="delivery_time",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    delivery_time: Mapped[time] = mapped_column(Time, nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
