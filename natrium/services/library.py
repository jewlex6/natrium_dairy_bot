"""Библиотека (этап 04, фаза B): темы, карточки уровней ученика и материалы `library` / `onboarding`. Только чтение."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, ContentItem

TOPICS = ("nutrition", "sleep", "activity", "habits")
PAGE_SIZE = 8
LEVEL_CARD_STATUSES = ("active", "deferred", "closed")  # когда-либо назначенные и начатые уровни
ICONS = {"telegram_post": "📝", "podcast": "🎧", "card": "🗂️", "research": "📄", "guide": "📖", "video": "🎬",
         "template": "🧩"}


# Тип материала для Mini App: фильтр библиотеки и вид карточки. Руководство — карточка, исследование — пост.
KIND_BY_SOURCE = {
    "telegram_post": "post", "research": "post", "video": "video", "podcast": "podcast",
    "card": "card", "guide": "card", "template": "template",
}
KINDS = ("post", "video", "podcast", "card", "template")


def item_kind(item: ContentItem) -> str:
    return KIND_BY_SOURCE.get(item.source_type, "card")


@dataclass(frozen=True)
class Page:
    items: list[ContentItem]
    page: int  # с нуля, после зажатия в допустимые границы
    pages: int
    total: int


async def level_cards(session: AsyncSession, user_id: int, topic: str) -> list[Assignment]:
    """По одному (последнему) назначению на каждый начатый уровень темы-направления; по возрастанию уровня."""
    if topic not in ("nutrition", "sleep", "activity"):
        return []
    rows = (await session.scalars(
        select(Assignment).where(
            Assignment.user_id == user_id, Assignment.direction_code == topic,
            Assignment.status.in_(LEVEL_CARD_STATUSES), Assignment.return_of_assignment_id.is_(None))
        .order_by(Assignment.id)
    )).all()
    latest: dict[int, Assignment] = {}
    for a in rows:
        latest[a.level_id] = a
    return sorted(latest.values(), key=lambda a: a.id)


async def topic_items(session: AsyncSession, topic: str) -> list[ContentItem]:
    return list((await session.scalars(
        select(ContentItem).where(
            ContentItem.topic == topic, ContentItem.level_id.is_(None), ContentItem.role.in_(("library", "onboarding")))
        .order_by(ContentItem.position, ContentItem.id)
    )).all())


async def items_page(session: AsyncSession, topic: str, page: int, kind: str | None = None) -> Page:
    items = await topic_items(session, topic)
    if kind is not None:
        items = [item for item in items if item_kind(item) == kind]
    pages = max((len(items) + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    page = min(max(page, 0), pages - 1)
    return Page(items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE], page, pages, len(items))


async def item_page_of(session: AsyncSession, item: ContentItem) -> int:
    items = await topic_items(session, item.topic)
    index = next((i for i, x in enumerate(items) if x.id == item.id), 0)
    return index // PAGE_SIZE
