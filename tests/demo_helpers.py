"""Помощники демо-тестов: мир с DEMO_MODE, демо-ученик, снимки данных."""

from datetime import datetime

import pytest
from sqlalchemy import func, select, text

from natrium.db import Base
from natrium.models import TelegramUser
from natrium.services.demo import SCENARIOS
from natrium.services.users import TelegramIdentity, register_user
from tests.factories import make_world

DEMO_TG = 990_000_101


@pytest.fixture
async def dworld(session_factory, clock, settings):
    """World с включённым DEMO_MODE (планировщик и диспетчер видят demo_mode=True)."""
    return await make_world(session_factory, clock, settings.model_copy(update={"demo_mode": True}))


async def make_demo_user(world, telegram_id: int = DEMO_TG, name: str = "Демо Аня", is_demo: bool = True) -> int:
    async with world.session_factory() as s:
        user, _ = await register_user(
            s, TelegramIdentity(telegram_id=telegram_id, username="demo_test", first_name=name),
            now=world.clock.now(), default_timezone="Europe/Moscow")
        user.is_demo = is_demo
        await s.commit()
        return user.id


async def prepare(world, user_id: int, key: str, now: datetime | None = None) -> str:
    """Подготовка сценария (как роут/CLI): одна транзакция + commit."""
    async with world.session_factory() as s:
        user = await s.get(TelegramUser, user_id)
        message = await SCENARIOS[key].prepare(s, user, now or world.clock.now(), world.settings)
        await s.commit()
    return message


async def counts(world, user_id: int) -> dict[str, int]:
    """Число строк ученика по каждой таблице с user_id (кроме telegram_users) — для сравнения «до/после»."""
    out: dict[str, int] = {}
    async with world.session_factory() as s:
        for t in Base.metadata.sorted_tables:
            if "user_id" in t.c and t.name != "telegram_users":
                out[t.name] = await s.scalar(select(func.count()).select_from(t).where(t.c.user_id == user_id))
    return out


async def snapshot(world, user_id: int) -> dict[str, list]:
    """Полный снимок строк ученика (для проверки, что чужие данные не изменились)."""
    out: dict[str, list] = {}
    async with world.session_factory() as s:
        for t in Base.metadata.sorted_tables:
            if "user_id" in t.c:
                rows = (await s.execute(select(t).where(t.c.user_id == user_id).order_by(*t.primary_key.columns))).all()
                out[t.name] = [tuple(r) for r in rows]
        cl = await s.execute(text(
            "SELECT l.* FROM checklist_lines l JOIN checklists c ON c.id = l.checklist_id WHERE c.user_id = :u ORDER BY l.id"),
            {"u": user_id})
        out["checklist_lines"] = [tuple(r) for r in cl.all()]
    return out
