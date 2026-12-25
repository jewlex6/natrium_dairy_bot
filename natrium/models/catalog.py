"""Каталог программы: направления, уровни и записи контента.

Сидовые записи хранят seed_snapshot — значения полей на момент последней загрузки сида.
Повторная загрузка обновляет только поля, которые администратор не менял (см. services/catalog.py).
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from natrium.db import Base, TimestampMixin

DIRECTIONS = ("nutrition", "sleep", "activity")
TIERS = ("main", "advanced")
CADENCES = ("daily", "weekly")
DAY_MODES = ("any", "pick_days", "workdays")
REPORT_SCOPES = ("day", "night")
CONTENT_TOPICS = ("nutrition", "sleep", "activity", "habits", "onboarding")
CONTENT_ROLES = ("why", "how", "deep", "library", "onboarding")
CONTENT_SOURCES = ("guide", "telegram_post", "podcast", "card", "video", "template", "research")
CONTENT_STATUSES = ("ready", "preparing")


_POINTS_DEFAULT = text("50")  # поле LevelChallenge.text затеняет sqlalchemy.text внутри класса


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Direction(TimestampMixin, Base):
    __tablename__ = "directions"

    code: Mapped[str] = mapped_column(String(16), primary_key=True)
    title: Mapped[str] = mapped_column(String(64), nullable=False)
    emoji: Mapped[str] = mapped_column(String(8), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    seed_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class Level(TimestampMixin, Base):
    """Одно задание направления.

    Частота:
      * target_per_week — цель уровня (успешных дней/раз в неделю для чек-поинта);
      * target_choices — если задан, человек выбирает цель из списка (закупка «1 или 2»),
        target_per_week тогда — минимальное допустимое значение;
      * min_start_per_week — минимальная своя частота для лесенки (NULL — стартуем сразу с цели);
      * day_mode — any (ежедневно, дни для планирования), pick_days (человек выбирает дни),
        workdays (рабочие дни — подсказка в rules.default_days, без предвыбора);
      * rules — исключения: состав недельной цели, окна сна, дробление прогулки и т. п.
    report_scope = night — строка отмечается за прошедшую ночь отчётного дня.
    """

    __tablename__ = "levels"
    __table_args__ = (
        UniqueConstraint(
            "direction_code", "position", name="uq_levels_direction_position", deferrable=True, initially="DEFERRED"
        ),
        CheckConstraint("position >= 1", name="position_positive"),
        CheckConstraint(_in("tier", TIERS), name="tier"),
        CheckConstraint(_in("cadence", CADENCES), name="cadence"),
        CheckConstraint(_in("day_mode", DAY_MODES), name="day_mode"),
        CheckConstraint(_in("report_scope", REPORT_SCOPES), name="report_scope"),
        CheckConstraint("target_per_week BETWEEN 1 AND 7", name="target_range"),
        CheckConstraint(
            "min_start_per_week IS NULL OR (min_start_per_week BETWEEN 1 AND target_per_week)",
            name="min_start_range",
        ),
        CheckConstraint(
            "plan_b_target_per_week IS NULL OR plan_b_target_per_week BETWEEN 1 AND 7",
            name="plan_b_target_range",
        ),
        CheckConstraint("difficulty BETWEEN 1 AND 5", name="difficulty_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    direction_code: Mapped[str] = mapped_column(
        String(16), ForeignKey("directions.code", ondelete="RESTRICT"), nullable=False
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    tier: Mapped[str] = mapped_column(String(16), nullable=False)
    difficulty: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("1"))
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    task_text: Mapped[str] = mapped_column(Text, nullable=False)
    checklist_template: Mapped[str] = mapped_column(Text, nullable=False)
    cadence: Mapped[str] = mapped_column(String(16), nullable=False)
    target_per_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    target_choices: Mapped[list[int] | None] = mapped_column(ARRAY(SmallInteger))
    min_start_per_week: Mapped[int | None] = mapped_column(SmallInteger)
    day_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    report_scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'day'"))
    plan_b_text: Mapped[str] = mapped_column(Text, nullable=False)
    plan_b_target_per_week: Mapped[int | None] = mapped_column(SmallInteger)
    why_text: Mapped[str] = mapped_column(Text, nullable=False)
    materials_text: Mapped[str | None] = mapped_column(Text)
    prep_step_text: Mapped[str | None] = mapped_column(Text)
    required_params: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    seed_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    direction: Mapped[Direction] = relationship(lazy="raise")
    content_items: Mapped[list["ContentItem"]] = relationship(back_populates="level", lazy="raise")


class ContentItem(TimestampMixin, Base):
    """Материал: карточка, пост канала, выпуск подкаста, видео, шаблон.

    status = preparing — материала ещё нет, бот и Mini App показывают «ещё не готов».
    """

    __tablename__ = "content_items"
    __table_args__ = (
        CheckConstraint(_in("topic", CONTENT_TOPICS), name="topic"),
        CheckConstraint(_in("role", CONTENT_ROLES), name="role"),
        CheckConstraint(_in("source_type", CONTENT_SOURCES), name="source_type"),
        CheckConstraint(_in("status", CONTENT_STATUSES), name="status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    level_id: Mapped[int | None] = mapped_column(ForeignKey("levels.id", ondelete="RESTRICT"), index=True)
    topic: Mapped[str] = mapped_column(String(16), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("0"))
    seed_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    level: Mapped[Level | None] = relationship(back_populates="content_items", lazy="raise")


class DeletedContentItem(Base):
    """Ключ материала из сида, удалённого в админке: повторная загрузка сида его не создаёт."""

    __tablename__ = "deleted_content_items"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class ContentProgress(Base):
    """Материал, который пользователь открыл из Mini App («изучено»). Очков за изучение нет."""

    __tablename__ = "content_progress"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_users.id", ondelete="CASCADE"), primary_key=True
    )
    content_item_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("content_items.id", ondelete="CASCADE"), primary_key=True
    )
    studied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LevelChallenge(TimestampMixin, Base):
    """Мини-челлендж уровня: место 1-й или 2-й недели на нём. text IS NULL (или нет строки) — пропуск."""

    __tablename__ = "level_challenges"
    __table_args__ = (
        UniqueConstraint("level_id", "week", name="uq_level_challenges_level_week"),
        CheckConstraint("week IN (1, 2)", name="week"),
        CheckConstraint("points BETWEEN 1 AND 1000", name="points_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    level_id: Mapped[int] = mapped_column(ForeignKey("levels.id", ondelete="CASCADE"), nullable=False)
    week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    text: Mapped[str | None] = mapped_column(Text)
    points: Mapped[int] = mapped_column(Integer, nullable=False, server_default=_POINTS_DEFAULT)
    seed_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
