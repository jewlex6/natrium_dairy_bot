"""Награды и удержание (этап 04): серия, очки, достижения, похвала, карточки контента, опрос этапа.

Правила начислений — в services/rewards_rules.py, логика — в services/rewards.py. Все начисления идемпотентны:
points_ledger.event_key и user_achievements(user_id, achievement_key) уникальны.
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base

STREAK_DAY_STATUSES = ("filled", "frozen", "broken", "empty")
POINT_REASONS = (
    "daily_done", "weekly_done", "checklist_filled", "perfect_day", "week_goal", "prep_step", "challenge",
    "checkpoint", "comeback", "freeze_purchase", "demo_adjust",
)
PRAISE_SETS = ("done", "not_today", "perfect_day", "week_goal", "raise_frequency", "checkpoint")
CONTENT_DELIVERY_ROLES = ("why", "how", "deep")
CONTENT_DELIVERY_STATES = ("queued", "skipped")
SURVEY_STATUSES = ("open", "completed")
OUTBOX_MEDIA = ("photo", "copy")


_TRUE = text("true")  # поле PraisePhrase.text затеняет sqlalchemy.text внутри класса


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class UserRewards(Base):
    """Состояние наград ученика: очки, серия, заморозки, счётчики возвращения. Создаётся лениво."""

    __tablename__ = "user_rewards"
    __table_args__ = (
        CheckConstraint("points >= 0", name="points_nonneg"),
        CheckConstraint("spent_points >= 0", name="spent_points_nonneg"),
        CheckConstraint("freezes BETWEEN 0 AND 2", name="freezes_range"),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    points: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    spent_points: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    @property
    def earned_points(self) -> int:
        return self.points + self.spent_points

    streak: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    best_streak: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    freezes: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("1"))
    settled_day_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    last_report_date: Mapped[date | None] = mapped_column(Date)
    run_start_checklist_id: Mapped[int | None] = mapped_column(BigInteger)
    missed_run: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    filled_run: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    honest_run: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    comeback_armed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    status_key: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'start'"))
    last_praise: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StreakDay(Base):
    """Учтённый день серии. Пишется только при расчёте дня, строго по порядку program_day_index."""

    __tablename__ = "streak_days"
    __table_args__ = (
        CheckConstraint(_in("status", STREAK_DAY_STATUSES), name="status"),
        Index("ix_streak_days_user_day", "user_id", "program_day_index"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    checklist_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("checklists.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    program_day_index: Mapped[int] = mapped_column(Integer, nullable=False)
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False)
    streak_after: Mapped[int] = mapped_column(Integer, nullable=False)
    freezes_after: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PointsLedger(Base):
    """Журнал очков. event_key выводится из источника начисления, поэтому повтор ничего не удваивает."""

    __tablename__ = "points_ledger"
    __table_args__ = (
        CheckConstraint(_in("reason", POINT_REASONS), name="reason"),
        Index("ix_points_ledger_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    event_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    reason: Mapped[str] = mapped_column(String(16), nullable=False)
    points: Mapped[int] = mapped_column(Integer, nullable=False)
    report_date: Mapped[date | None] = mapped_column(Date)
    program_week: Mapped[int | None] = mapped_column(SmallInteger)
    checklist_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("checklists.id", ondelete="SET NULL"))
    line_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("checklist_lines.id", ondelete="SET NULL"))
    assignment_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("assignments.id", ondelete="SET NULL"))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UserAchievement(Base):
    __tablename__ = "user_achievements"
    __table_args__ = (UniqueConstraint("user_id", "achievement_key", name="uq_user_achievements_user_key"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    achievement_key: Mapped[str] = mapped_column(String(48), nullable=False)
    unlocked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_key: Mapped[str] = mapped_column(String(128), nullable=False)
    # где показано уведомление: checklist:<id> (итог дня), week:<n> (итог недели), milestone:<n>, иначе — сообщение
    context: Mapped[str] = mapped_column(String(64), nullable=False)


class PraisePhrase(Base):
    """Фраза-реакция на отметку. Сид с сохранением правок администратора (services/catalog.py)."""

    __tablename__ = "praise_phrases"
    __table_args__ = (
        UniqueConstraint("set_key", "position", name="uq_praise_phrases_set_key_position"),
        CheckConstraint(_in("set_key", PRAISE_SETS), name="set_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    set_key: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=_TRUE)
    seed_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ContentDelivery(Base):
    """Карточка «Зачем / Как / Глубже» назначения: одна на роль (ключ идемпотентности отправки)."""

    __tablename__ = "content_deliveries"
    __table_args__ = (
        UniqueConstraint("assignment_id", "role", name="uq_content_deliveries_assignment_role"),
        CheckConstraint(_in("role", CONTENT_DELIVERY_ROLES), name="role"),
        CheckConstraint(_in("state", CONTENT_DELIVERY_STATES), name="state"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assignment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(8), nullable=False)
    day: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    program_day_index: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(8), server_default=text("'queued'"), nullable=False)
    outbox_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Survey(Base):
    """Опрос по итогам этапа (один на пользователя и этап)."""

    __tablename__ = "surveys"
    __table_args__ = (
        UniqueConstraint("user_id", "stage", name="uq_surveys_user_stage"),
        CheckConstraint(_in("status", SURVEY_STATUSES), name="status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    stage: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default=text("'open'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SurveyAnswer(Base):
    __tablename__ = "survey_answers"
    __table_args__ = (UniqueConstraint("survey_id", "question_key", name="uq_survey_answers_survey_question"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    survey_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("surveys.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    question_key: Mapped[str] = mapped_column(String(32), nullable=False)
    answer: Mapped[str] = mapped_column(String(32), nullable=False)
    # что ученик видел в момент ответа: правки опроса не меняют историю
    question_text: Mapped[str | None] = mapped_column(Text)
    answer_text: Mapped[str | None] = mapped_column(Text)
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SurveyQuestion(Base):
    """Вопрос опроса. Удаление — is_active=false: на key ссылаются ответы и кнопки в чатах."""

    __tablename__ = "survey_questions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=_TRUE)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class SurveyOption(Base):
    __tablename__ = "survey_options"
    __table_args__ = (UniqueConstraint("question_id", "key", name="uq_survey_options_question_key"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("survey_questions.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=_TRUE)
    offers_trainer: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


class SurveySettings(Base):
    """Одна строка: настройки опроса; updated_at — версия всей формы конструктора."""

    __tablename__ = "survey_settings"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=_TRUE)
    show_in_app: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
