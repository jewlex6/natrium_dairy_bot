"""Пользователь Telegram и параметры его профиля."""

from datetime import date, datetime, time
from uuid import UUID

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, String, Text, Time,
    UniqueConstraint, Uuid, func, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from natrium.db import Base, TimestampMixin

CHECKLIST_MODES = ("morning_yesterday", "evening_today")


class TelegramUser(Base):
    """Ученик. Создаётся один раз по telegram_id (upsert при любом апдейте)."""

    __tablename__ = "telegram_users"
    __table_args__ = (CheckConstraint("profile_generation >= 0", name="profile_generation"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str | None] = mapped_column(String(128))
    last_name: Mapped[str | None] = mapped_column(String(128))
    language_code: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Демо-метка ученика (этап 05): включает демо-панель в админке, если выключено демо-окружение — ничего не меняет.
    is_demo: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    trainer_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("trainers.id", ondelete="SET NULL"), index=True
    )
    recovery_id: Mapped[UUID] = mapped_column(Uuid, unique=True, server_default=text("gen_random_uuid()"))
    profile_generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))

    profile: Mapped["UserProfile"] = relationship(back_populates="user", uselist=False, lazy="raise")

    @property
    def display_name(self) -> str:
        parts = [p for p in (self.first_name, self.last_name) if p]
        return " ".join(parts) or (f"@{self.username}" if self.username else str(self.telegram_id))


class UserProfile(TimestampMixin, Base):
    """Настройки ученика. Поля онбординга заполняет этап 02; до этого они NULL."""

    __tablename__ = "user_profiles"
    __table_args__ = (
        CheckConstraint(
            "checklist_mode IS NULL OR checklist_mode IN ('morning_yesterday', 'evening_today')",
            name="checklist_mode",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, server_default=text("'Europe/Moscow'"))
    checklist_mode: Mapped[str | None] = mapped_column(String(32))
    checklist_time: Mapped[time | None] = mapped_column(Time)
    reminders_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    goal_long: Mapped[str | None] = mapped_column(Text)
    goal_short: Mapped[str | None] = mapped_column(Text)
    # Параметры сна по умолчанию; при назначении уровня копируются в снимок назначения.
    wake_window_start: Mapped[time | None] = mapped_column(Time)
    bedtime: Mapped[time | None] = mapped_column(Time)
    onboarding_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Шаг онбординга: timezone, mode, time, goal_long, goal_short, tasks, done.
    onboarding_step: Mapped[str | None] = mapped_column(String(32))
    # Какого текстового ввода ждём (хранится в БД, чтобы перезапуск бота не терял сценарий).
    awaiting_input: Mapped[str | None] = mapped_column(String(64))
    # id сообщения с последним открытым вопросом (чтобы после ввода править его в итог, а не копить сообщения).
    prompt_message_id: Mapped[int | None] = mapped_column(BigInteger)
    timezone_request: Mapped[str | None] = mapped_column(String(32))
    delete_data_token: Mapped[str | None] = mapped_column(String(32))
    delete_data_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    diary_sessions_revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Отчётная дата первого чек-листа; сохраняется один раз при завершении онбординга.
    program_start_date: Mapped[date | None] = mapped_column(Date)
    # Досрочная выдача чек-листа («Отправить сейчас»): запрос, который ждёт планировщика, и момент последнего
    # использования (не чаще раза за локальный день; день считается по текущему поясу).
    early_checklist_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    early_checklist_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[TelegramUser] = relationship(back_populates="profile", lazy="raise")


class DeletionLogState(Base):
    __tablename__ = "deletion_log_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("exported_position BETWEEN 0 AND position", name="positions"),
        CheckConstraint(
            "(reconciled_nonce IS NULL) = (reconciled_digest IS NULL)", name="reconciliation",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    contour_id: Mapped[UUID] = mapped_column(Uuid, server_default=text("gen_random_uuid()"))
    position: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    exported_position: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    reconciled_nonce: Mapped[UUID | None] = mapped_column(Uuid)
    reconciled_digest: Mapped[str | None] = mapped_column(String(64))


class DeletionEvent(Base):
    __tablename__ = "deletion_events"
    __table_args__ = (
        CheckConstraint("position > 0", name="position"),
        CheckConstraint("generation >= 0", name="generation"),
        UniqueConstraint("owner_id", "generation"),
    )

    position: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    event_id: Mapped[UUID] = mapped_column(Uuid, unique=True, server_default=text("gen_random_uuid()"))
    owner_id: Mapped[UUID] = mapped_column(Uuid)
    generation: Mapped[int] = mapped_column(BigInteger)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
