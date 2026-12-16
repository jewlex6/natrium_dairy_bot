"""Независимые шаблоны блюд. Записи меняются под блокировкой пользователя."""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import SavedDish
from natrium.services.nutrition.meals import Food, Item, make_food


class NotFound(ValueError):
    pass


class Conflict(ValueError):
    pass


class Dish(Food):
    id: str
    version: int


class Page(BaseModel):
    dishes: list[Dish]
    has_more: bool


def _view(row: SavedDish) -> Dish:
    food = make_food(row.name, [Item.model_validate(item) for item in row.items])
    return Dish(**food.model_dump(), id=str(row.id), version=row.version)


async def list_dishes(session: AsyncSession, user_id: int, q: str, limit: int, offset: int) -> Page:
    stmt = select(SavedDish).where(SavedDish.user_id == user_id)
    if q:
        stmt = stmt.where(SavedDish.name.icontains(q, autoescape=True))
    rows = (await session.scalars(
        stmt.order_by(func.lower(SavedDish.name), SavedDish.id).offset(offset).limit(limit + 1)
    )).all()
    return Page(dishes=[_view(row) for row in rows[:limit]], has_more=len(rows) > limit)


async def _require(session: AsyncSession, user_id: int, dish_id: UUID) -> SavedDish:
    row = await session.get(SavedDish, (user_id, dish_id), populate_existing=True)
    if row is None:
        raise NotFound
    return row


async def get(session: AsyncSession, user_id: int, dish_id: UUID) -> Dish:
    return _view(await _require(session, user_id, dish_id))


async def save(session: AsyncSession, user_id: int, dish_id: UUID, version: int, food: Food) -> Dish:
    if version == 0:
        if await session.get(SavedDish, (user_id, dish_id), populate_existing=True) is not None:
            raise Conflict
        row = SavedDish(user_id=user_id, id=dish_id)
        session.add(row)
    else:
        row = await _require(session, user_id, dish_id)
        if row.version != version or version == 2**63 - 1:
            raise Conflict
    row.version = version + 1
    row.name = food.name
    row.items = [item.model_dump(mode="json") for item in food.items]
    await session.flush()
    return _view(row)


async def delete(session: AsyncSession, user_id: int, dish_id: UUID, version: int) -> None:
    row = await _require(session, user_id, dish_id)
    if row.version != version:
        raise Conflict
    await session.delete(row)
