"""Тренеры учеников и очередь уведомлений им."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base

NOTIFICATION_STATES = ("pending", "sending", "sent", "uncertain", "failed")


class Trainer(Base):
    """Тренер. `username` задаёт админ; личность определяет только `telegram_id`, который он подтвердил."""

    __tablename__ = "trainers"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)  # без @, нижний регистр
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class TrainerNotification(Base):
    """Отдельно от bot_outbox: там обязателен chat_id, а до первого диалога с тренером его нет."""

    __tablename__ = "trainer_notifications"
    __table_args__ = (
        CheckConstraint("state IN ('pending', 'sending', 'sent', 'uncertain', 'failed')", name="state"),
        Index("ix_trainer_notifications_due", "state", "not_before"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trainer_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("trainers.id", ondelete="CASCADE"), nullable=False)
    # Ученик. Имя колонки важно: таблицы с user_id чистит сброс данных ученика.
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    ref_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
