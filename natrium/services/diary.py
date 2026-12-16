"""Единый дневник бота и Mini App. Транзакцией управляет вызывающий код."""

import re
from datetime import UTC, date, datetime
from itertools import groupby
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from sqlalchemy import delete, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.clock import SystemClock
from natrium.config import get_settings
from natrium.models import DiaryAnalysisOperation, DiaryAnalysisUsage, DiaryEntry, DiaryEntryItem, UserProfile
from natrium.services.access import get_access_status
from natrium.services.nutrition.meals import (
    Food as Food, FoodFields, Item, Items, Nutrients as Nutrients, PositiveAmount, aggregate,
    legacy_item, make_food, normalize_entry_id as normalize_entry_id,
)
from natrium.services.users import lock_telegram_user

Meal = Literal["Завтрак", "Обед", "Ужин", "Перекус"]
Revision = Annotated[int, Field(ge=0, lt=2**63)]


class Goals(Nutrients):
    kcal: PositiveAmount
    protein: PositiveAmount
    fat: PositiveAmount
    carbs: PositiveAmount


def parse_day(value: str) -> date:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Ожидается дата YYYY-MM-DD")
    return date.fromisoformat(value)


class EntryWrite(FoodFields):
    id: str
    date: str
    meal: Meal
    items: Items | None = None
    revision: Revision | None = None

    _normalize_id = field_validator("id")(normalize_entry_id)

    @field_validator("date")
    @classmethod
    def valid_date(cls, value: str) -> str:
        return parse_day(value).isoformat()

    @model_validator(mode="after")
    def check_contract(self) -> "EntryWrite":
        supplied = self.model_fields_set & {"items", "revision"}
        if supplied and (self.items is None or self.revision is None):
            raise ValueError("Передайте состав вместе с версией")
        if self.items is not None:
            self.grams, self.per100 = aggregate(self.items)
        return self


class Entry(EntryWrite):
    items: Items
    revision: Annotated[int, Field(ge=1, lt=2**63)]


class EntryConflict(ValueError):
    pass


class AnalysisConflict(ValueError):
    pass


def _item(row: DiaryEntryItem) -> Item:
    return Item(
        id=str(row.id), name=row.name, grams=row.grams, per100=row.per100,
        source=row.source, estimated=row.estimated,
    )


async def list_entries(
    session: AsyncSession, user_id: int, *,
    start: date | None = None, end: date | None = None,
    before: tuple[date, UUID] | None = None, limit: int | None = None,
    entry_id: UUID | None = None,
) -> list[Entry]:
    parents = select(
        DiaryEntry.user_id, DiaryEntry.id, DiaryEntry.report_date, DiaryEntry.revision, DiaryEntry.data,
    ).where(DiaryEntry.user_id == user_id)
    if entry_id is not None:
        parents = parents.where(DiaryEntry.id == entry_id)
    if start is not None:
        parents = parents.where(DiaryEntry.report_date.between(start, end))
    if before is not None:
        parents = parents.where(tuple_(DiaryEntry.report_date, DiaryEntry.id) < before)
    if limit is not None:
        parents = parents.order_by(DiaryEntry.report_date.desc(), DiaryEntry.id.desc()).limit(limit)
    parents = parents.subquery()
    order = (parents.c.report_date.desc(), parents.c.id.desc()) if start is not None else (parents.c.id,)
    stmt = select(parents, DiaryEntryItem).outerjoin(
        DiaryEntryItem,
        (DiaryEntryItem.user_id == parents.c.user_id) & (DiaryEntryItem.entry_id == parents.c.id),
    ).order_by(*order, DiaryEntryItem.position)
    entries = []
    for entry_id, rows in groupby(await session.execute(stmt), key=lambda row: row.id):
        first, *rest = rows
        items = [_item(row[-1]) for row in (first, *rest) if row[-1] is not None]
        food = make_food(first.data["name"], items)
        entries.append(Entry(
            **food.model_dump(), id=str(entry_id), date=first.report_date.isoformat(),
            meal=first.data["meal"], revision=first.revision,
        ))
    return entries


async def save_entry(session: AsyncSession, user_id: int, entry: EntryWrite) -> Entry:
    # Use the same lock as account reset, including for a missing entry.
    if await lock_telegram_user(session, user_id) is None:
        raise EntryConflict
    key = (user_id, UUID(entry.id))
    row = await session.get(DiaryEntry, key, populate_existing=True)
    current_revision = row.revision if row else 0
    if entry.revision is not None and entry.revision != current_revision:
        raise EntryConflict

    items = entry.items
    if items is None:
        previous = (await session.scalars(select(DiaryEntryItem).where(
            DiaryEntryItem.user_id == user_id, DiaryEntryItem.entry_id == key[1],
        ).limit(2))).all() if row else []
        if row and len(previous) != 1:
            raise EntryConflict
        items = [legacy_item(entry, previous=_item(previous[0]) if previous else None)]

    saved = Entry(**entry.model_dump(exclude={"items", "revision"}), items=items, revision=current_revision + 1)
    mirror = saved.model_dump(exclude={"items", "revision"})
    if row is None:
        row = DiaryEntry(user_id=user_id, id=key[1])
        session.add(row)
    else:
        await session.execute(delete(DiaryEntryItem).where(
            DiaryEntryItem.user_id == user_id, DiaryEntryItem.entry_id == key[1],
        ))
    row.data = mirror
    row.report_date = parse_day(saved.date)
    row.revision = saved.revision
    await session.flush()
    await session.execute(insert(DiaryEntryItem), [
        dict(user_id=user_id, entry_id=key[1], id=UUID(item.id), position=position,
             name=item.name, grams=item.grams, per100=item.per100.model_dump(),
             source=item.source, estimated=item.estimated)
        for position, item in enumerate(items)
    ])
    return saved


async def delete_entry(session: AsyncSession, user_id: int, entry_id: str) -> None:
    await lock_telegram_user(session, user_id)
    await session.execute(delete(DiaryEntry).where(
        DiaryEntry.user_id == user_id, DiaryEntry.id == UUID(normalize_entry_id(entry_id))
    ))


async def local_today(session: AsyncSession, user_id: int, now: datetime) -> str:
    timezone = await session.scalar(select(UserProfile.timezone).where(UserProfile.user_id == user_id))
    try:
        zone = ZoneInfo(timezone or get_settings().default_timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = UTC
    return now.astimezone(zone).date().isoformat()


async def get_goals(session: AsyncSession, user_id: int, now: datetime | None = None) -> Nutrients | None:
    """Читает норму на локальную дату через общий сервис питания."""
    from natrium.services.nutrition import goals as nutrition

    day = date.fromisoformat(await local_today(session, user_id, now or SystemClock().now()))
    return await nutrition.get_goals(session, user_id, day)


async def save_goals(
    session: AsyncSession, user_id: int, goals: Goals, now: datetime | None = None,
) -> Nutrients:
    """Сохраняет ручную норму. Коммит выполняет вызывающий код."""
    from natrium.services.nutrition import goals as nutrition

    if await lock_telegram_user(session, user_id) is None:
        raise ValueError("Пользователь дневника не найден")
    day = date.fromisoformat(await local_today(session, user_id, now or SystemClock().now()))
    return await nutrition.save_manual(session, user_id, day, goals, expected_version=None)


async def check_access(session: AsyncSession, user_id: int, now: datetime) -> None:
    if not (await get_access_status(session, user_id, now=now)).is_active:
        raise PermissionError("Доступ к Натриуму закрыт")


async def reserve_analysis(
    session: AsyncSession, user_id: int, now: datetime, *, operation_id: str | None = None,
) -> None:
    if await lock_telegram_user(session, user_id) is None:
        raise PermissionError("Доступ к Натриуму закрыт")
    await check_access(session, user_id, now)
    if operation_id is None:
        await _increment_analysis_usage(session, user_id, now)
        return

    # При отказе по квоте можно продолжить транзакцию без записи отклонённого ключа.
    async with session.begin_nested():
        stmt = insert(DiaryAnalysisOperation).values(
            user_id=user_id, operation_id=UUID(operation_id), created_at=now,
        ).on_conflict_do_nothing().returning(DiaryAnalysisOperation.operation_id)
        if await session.scalar(stmt) is None:
            raise AnalysisConflict("Анализ с этим идентификатором уже запущен")
        await _increment_analysis_usage(session, user_id, now)


async def _increment_analysis_usage(session: AsyncSession, user_id: int, now: datetime) -> None:
    limit = get_settings().diary_ai_daily_limit
    stmt = insert(DiaryAnalysisUsage).values(user_id=user_id, day=now.astimezone(UTC).date(), count=1)
    count = await session.scalar(stmt.on_conflict_do_update(
        index_elements=[DiaryAnalysisUsage.user_id, DiaryAnalysisUsage.day],
        set_={"count": DiaryAnalysisUsage.count + 1},
        where=DiaryAnalysisUsage.count < limit,
    ).returning(DiaryAnalysisUsage.count))
    if count is None:
        raise ValueError("Достигнут дневной лимит анализа")
