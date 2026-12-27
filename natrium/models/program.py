"""Программа ученика: назначения, чек-листы со строками и журнал событий (этап 02).

Назначение хранит снимок параметров уровня (изменения каталога применяются только к новым назначениям).
Чек-лист — снимок выдачи за отчётный день: режим, пояс и дедлайн фиксируются при выдаче.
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
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from natrium.db import Base, TimestampMixin

ASSIGNMENT_STATUSES = ("setup", "scheduled", "active", "deferred", "closed")
CLOSE_REASONS = ("replaced", "consolidated", "superseded", "reconsolidated")
OFFER_KINDS = ("raise_frequency", "low_performance", "accelerated_failed", "plan_b_return", "habit_slipping")
OFFER_STATUSES = ("open", "answered", "expired")
HABIT_ANSWERS = ("yes", "sometimes", "no")
OUTBOX_STATES = ("pending", "sending", "sent", "uncertain", "failed")
OUTBOX_MEDIA = ("photo", "copy")
SETUP_STEPS = ("variant", "frequency", "days", "params", "prep", "done")
EXCUSED_REASONS = ("not_delivered", "outage")  # почему день не учитывается в зачёте
DELIVERY_STATES = ("pending", "sending", "sent", "uncertain", "failed")
SOFT_STATES = ("sending", "sent", "uncertain", "failed")  # напоминание и итог дня
LINE_KINDS = ("daily", "weekly_planned", "weekly_offplan")
WORKOUT_TYPES = ("strength", "other")
LINE_ANSWERS = ("done", "not_today", "postponed", "failed", "missed")
EVENT_KINDS = (
    "onboarding_completed",
    "assignment_activated",
    "already_doing",
    "prep_step_done",
    "line_answered",
    "weekly_postponed",
    "checklist_completed",
    "checklist_closed",
    # этап 03
    "week_closed",
    "week_goal_met",
    "perfect_week",
    "checkpoint_reached",
    "level_scheduled",
    "assignment_closed",
    "frequency_changed",
    "plan_b_started",
    "plan_b_finished",
    "accelerated_dropped",
    "habit_check_answered",
    "habit_returned",
    "habit_reconsolidated",
    "advanced_unlocked",
    "direction_main_completed",
    "direction_completed",
    "program_completed",
    "challenge_completed",
    "stage_completed",
    # этап 04
    "streak_milestone",
    "freeze_awarded",
    "freeze_used",
    "status_reached",
    "achievement_unlocked",
    "comeback",
    "survey_completed",
    "content_queued",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Assignment(TimestampMixin, Base):
    """Назначение уровня ученику.

    На направление — не больше одного `active`, одного «следующего» (`setup` или `scheduled`) и одного `deferred`.
    """

    __tablename__ = "assignments"
    __table_args__ = (
        CheckConstraint(_in("status", ASSIGNMENT_STATUSES), name="status"),
        CheckConstraint("setup_step IS NULL OR " + _in("setup_step", SETUP_STEPS), name="setup_step"),
        CheckConstraint("close_reason IS NULL OR " + _in("close_reason", CLOSE_REASONS), name="close_reason"),
        Index(
            "uq_assignments_active_direction", "user_id", "direction_code",
            unique=True, postgresql_where=text("status = 'active'"),
        ),
        Index(
            "uq_assignments_next_direction", "user_id", "direction_code",
            unique=True, postgresql_where=text("status IN ('setup', 'scheduled')"),
        ),
        Index(
            "uq_assignments_deferred_direction", "user_id", "direction_code",
            unique=True, postgresql_where=text("status = 'deferred'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    direction_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("directions.code", ondelete="RESTRICT"), nullable=False
    )
    level_id: Mapped[int] = mapped_column(ForeignKey("levels.id", ondelete="RESTRICT"), nullable=False)
    level_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'setup'"))
    setup_step: Mapped[str | None] = mapped_column(String(16))
    target_per_week: Mapped[int | None] = mapped_column(SmallInteger)
    personal_per_week: Mapped[int | None] = mapped_column(SmallInteger)
    planned_weekdays: Mapped[list[int] | None] = mapped_column(ARRAY(SmallInteger))
    already_doing: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    plan_b: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    starts_program_week: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("1"))
    prep_step_done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # --- этап 03 ---
    accelerated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    checkpoint_week: Mapped[int | None] = mapped_column(SmallInteger)
    ended_week: Mapped[int | None] = mapped_column(SmallInteger)
    close_reason: Mapped[str | None] = mapped_column(String(16))
    closes_at_week: Mapped[int | None] = mapped_column(SmallInteger)
    pending_close_reason: Mapped[str | None] = mapped_column(String(16))
    resume_week: Mapped[int | None] = mapped_column(SmallInteger)
    return_of_assignment_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("assignments.id", ondelete="SET NULL")
    )
    pending_terms: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class Checklist(Base):
    """Выданный чек-лист за отчётный день. UNIQUE(user_id, report_date) — ключ идемпотентности выдачи."""

    __tablename__ = "checklists"
    __table_args__ = (
        UniqueConstraint("user_id", "report_date", name="uq_checklists_user_report_date"),
        UniqueConstraint("user_id", "program_day_index", name="uq_checklists_user_program_day"),
        CheckConstraint(_in("delivery_state", DELIVERY_STATES), name="delivery_state"),
        CheckConstraint("reminder_state IS NULL OR " + _in("reminder_state", SOFT_STATES + ("skipped",)),
                        name="reminder_state"),
        CheckConstraint("summary_state IS NULL OR " + _in("summary_state", SOFT_STATES), name="summary_state"),
        CheckConstraint("excused_reason IS NULL OR " + _in("excused_reason", EXCUSED_REASONS), name="excused_reason"),
        Index("ix_checklists_delivery", "delivery_state", "next_attempt_at"),
        Index("ix_checklists_open_deadline", "deadline_at", postgresql_where=text("closed_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    program_day_index: Mapped[int] = mapped_column(nullable=False)
    program_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    week_day: Mapped[int] = mapped_column(SmallInteger, nullable=False)

    delivery_state: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'pending'"))
    excused_reason: Mapped[str | None] = mapped_column(String(16))  # ставится один раз при закрытии
    delivery_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("0"))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    last_error: Mapped[str | None] = mapped_column(Text)

    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    reminder_state: Mapped[str | None] = mapped_column(String(16))
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    summary_state: Mapped[str | None] = mapped_column(String(16))
    summary_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ChecklistLine(Base):
    """Строка снимка. Ответ ставится один раз."""

    __tablename__ = "checklist_lines"
    __table_args__ = (
        UniqueConstraint("checklist_id", "direction_code", name="uq_checklist_lines_checklist_direction"),
        CheckConstraint(_in("kind", LINE_KINDS), name="kind"),
        CheckConstraint("answer IS NULL OR " + _in("answer", LINE_ANSWERS), name="answer"),
        CheckConstraint("answered_by IS NULL OR answered_by IN ('user', 'system')", name="answered_by"),
        CheckConstraint(
            "workout_type IS NULL OR (" + _in("workout_type", WORKOUT_TYPES)
            + " AND answer IS NOT NULL AND answer = 'done')",
            name="workout_type",
        ),
        Index("ix_checklist_lines_assignment", "assignment_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    checklist_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("checklists.id", ondelete="CASCADE"), nullable=False
    )
    assignment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False
    )
    direction_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("directions.code", ondelete="RESTRICT"), nullable=False
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    night_ending_on: Mapped[date | None] = mapped_column(Date)
    answer: Mapped[str | None] = mapped_column(String(16))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    answered_by: Mapped[str | None] = mapped_column(String(8))
    workout_type: Mapped[str | None] = mapped_column(String(8))
    postponed_to: Mapped[date | None] = mapped_column(Date)


class UserEvent(Base):
    """Журнал событий для этапов 03–04. Запись идемпотентна по event_key."""

    __tablename__ = "user_events"
    __table_args__ = (
        CheckConstraint(_in("kind", EVENT_KINDS), name="kind"),
        Index("ix_user_events_user_kind", "user_id", "kind"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    event_key: Mapped[str] = mapped_column(String(96), unique=True, nullable=False)
    report_date: Mapped[date | None] = mapped_column(Date)
    assignment_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("assignments.id", ondelete="SET NULL")
    )
    checklist_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("checklists.id", ondelete="SET NULL"))
    line_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("checklist_lines.id", ondelete="SET NULL"))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# --- этап 03: прогрессия -----------------------------------------------------------------------

class ProgramWeek(Base):
    """Итог личной программной недели. Одна запись на (пользователь, неделя): создаётся при окончательном закрытии."""

    __tablename__ = "program_weeks"
    __table_args__ = (UniqueConstraint("user_id", "program_week", name="uq_program_weeks_user_week"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    program_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    stage: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    first_report_date: Mapped[date] = mapped_column(Date, nullable=False)
    last_report_date: Mapped[date] = mapped_column(Date, nullable=False)
    days: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    completed_days: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    excused_days: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("0"))
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class DirectionWeek(Base):
    """Условия и итог направления за программную неделю (итог NULL, пока неделя не закрыта)."""

    __tablename__ = "direction_weeks"
    __table_args__ = (
        UniqueConstraint("user_id", "program_week", "direction_code", name="uq_direction_weeks_user_week_direction"),
        Index("ix_direction_weeks_assignment", "assignment_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    program_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    direction_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("directions.code", ondelete="RESTRICT"), nullable=False
    )
    assignment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False
    )
    level_key: Mapped[str] = mapped_column(String(64), nullable=False)
    level_position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    per_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    target: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    plan_b: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    accelerated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_return: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    done: Mapped[int | None] = mapped_column(SmallInteger)
    success: Mapped[bool | None] = mapped_column(Boolean)
    at_target: Mapped[bool | None] = mapped_column(Boolean)
    streak: Mapped[int | None] = mapped_column(SmallInteger)
    low_streak: Mapped[int | None] = mapped_column(SmallInteger)
    plan_b_streak: Mapped[int | None] = mapped_column(SmallInteger)
    outcome: Mapped[str | None] = mapped_column(String(24))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProgressOffer(Base):
    """Предложение пользователю (поднять/снизить частоту, План Б, советы…). Один вид на назначение и неделю."""

    __tablename__ = "progress_offers"
    __table_args__ = (
        UniqueConstraint("assignment_id", "kind", "source_week", name="uq_progress_offers_assignment_kind_week"),
        CheckConstraint(_in("kind", OFFER_KINDS), name="kind"),
        CheckConstraint(_in("status", OFFER_STATUSES), name="status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assignment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False
    )
    direction_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("directions.code", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    source_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    options: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'open'"))
    answer: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HabitCheck(Base):
    """Недельный вопрос «держится ли закреплённая привычка»."""

    __tablename__ = "habit_checks"
    __table_args__ = (
        UniqueConstraint("assignment_id", "program_week", name="uq_habit_checks_assignment_week"),
        CheckConstraint("answer IS NULL OR " + _in("answer", HABIT_ANSWERS), name="answer"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assignment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False
    )
    program_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    answer: Mapped[str | None] = mapped_column(String(16))
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChallengeCompletion(Base):
    """Выполненный мини-челлендж: один на ученика, неделю и направление. Текст и очки — на момент отметки."""

    __tablename__ = "challenge_completions"
    __table_args__ = (
        UniqueConstraint("user_id", "program_week", "direction_code",
                         name="uq_challenge_completions_user_week_direction"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    program_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    direction_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("directions.code", ondelete="RESTRICT"), nullable=False
    )
    level_id: Mapped[int | None] = mapped_column(ForeignKey("levels.id", ondelete="SET NULL"))
    text: Mapped[str] = mapped_column(Text, nullable=False)
    points: Mapped[int] = mapped_column(Integer, nullable=False)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BotOutbox(Base):
    """Исходящие сообщения прогрессии (итоги, предложения); тело рендерится при постановке.

    Повторы после сбоев — см. bot/outbox_sender.py."""

    __tablename__ = "bot_outbox"
    __table_args__ = (
        CheckConstraint(_in("state", OUTBOX_STATES), name="state"),
        CheckConstraint("media IS NULL OR " + _in("media", OUTBOX_MEDIA), name="media"),
        Index("ix_bot_outbox_due", "state", "not_before"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), nullable=False
    )
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    ref_key: Mapped[str] = mapped_column(String(96), unique=True, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    reply_markup: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # этап 04: эффект сообщения Telegram, вид вложения (photo — картинка из payload, copy — копия поста) и его данные
    effect_id: Mapped[str | None] = mapped_column(String(32))
    media: Mapped[str | None] = mapped_column(String(16))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'pending'"))
    # отправки с начала; не ушедшие (not_sent, retry_after) не считаются
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("0"))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
