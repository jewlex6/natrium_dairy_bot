"""Состояние демо-ученика (этап 06): какой сценарий подготовлен и запрошен ли «Следующий день»."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base


class DemoState(Base):
    """Одна строка на демо-ученика. Создаётся демо-сервисом; обычных учеников не касается."""

    __tablename__ = "demo_states"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    scenario: Mapped[str | None] = mapped_column(String(32))
    prepared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Маркер фазы 1 «Следующего дня»: пока не NULL, шаг планировщика `_demo` ещё не выдал новый чек-лист.
    next_day_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_note: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
