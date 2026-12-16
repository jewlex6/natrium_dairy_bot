"""Изученные материалы: отметка из Mini App и счётчики по темам библиотеки.

Материал считается изученным, когда пользователь открыл его из Mini App. Повторная отметка ничего не меняет.
Очков за изучение нет. Сервис не коммитит.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import ContentItem, ContentProgress
from natrium.services.content import item_ready
from natrium.services.library import TOPICS

NEW_FOR = timedelta(days=14)  # материал считается новым, пока не изучен и добавлен не раньше этого срока


@dataclass(frozen=True)
class ShelfCount:
    studied: int
    total: int
    new: int


class NotStudiable(LookupError):
    """Материала нет или он ещё не готов: открыть и изучить его нельзя."""


async def mark_studied(session: AsyncSession, user_id: int, content_item_id: int, now: datetime) -> bool:
    """Идемпотентная отметка «изучено». True — отметка поставлена сейчас, False — уже была."""
    item = await session.get(ContentItem, content_item_id)
    if item is None or not item_ready(item):
        raise NotStudiable(content_item_id)
    inserted = await session.scalar(
        insert(ContentProgress).values(user_id=user_id, content_item_id=content_item_id, studied_at=now)
        .on_conflict_do_nothing().returning(ContentProgress.content_item_id)
    )
    return inserted is not None


async def studied_ids(session: AsyncSession, user_id: int) -> set[int]:
    return set((await session.scalars(
        select(ContentProgress.content_item_id).where(ContentProgress.user_id == user_id)
    )).all())


async def studied_total(session: AsyncSession, user_id: int) -> int:
    """Сколько материалов изучено в целом (любые темы и уровни)."""
    return int(await session.scalar(
        select(func.count()).select_from(ContentProgress).where(ContentProgress.user_id == user_id)
    ) or 0)


def is_new(item: ContentItem, studied: set[int], now: datetime) -> bool:
    return item_ready(item) and item.id not in studied and item.created_at >= now - NEW_FOR


async def shelf_counts(session: AsyncSession, user_id: int, now: datetime) -> dict[str, ShelfCount]:
    """Изучено / всего / новых по каждой теме библиотеки (материалы темы без привязки к уровню)."""
    studied = await studied_ids(session, user_id)
    items = (await session.scalars(
        select(ContentItem).where(
            ContentItem.topic.in_(TOPICS), ContentItem.level_id.is_(None),
            ContentItem.role.in_(("library", "onboarding")),
        )
    )).all()
    result = {}
    for topic in TOPICS:
        rows = [item for item in items if item.topic == topic]
        result[topic] = ShelfCount(
            studied=sum(item.id in studied for item in rows), total=len(rows),
            new=sum(is_new(item, studied, now) for item in rows),
        )
    return result
