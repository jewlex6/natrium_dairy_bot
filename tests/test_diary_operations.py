import asyncio
from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from sqlalchemy import select

from natrium.models import DiaryAnalysisOperation, DiaryAnalysisUsage
from natrium.services import diary
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.demo.reset import reset_student
from tests.factories import create_user


async def test_reservation_is_atomic_and_uses_utc_day(world, session_factory, clock, monkeypatch):
    operation_id = uuid5(NAMESPACE_URL, "test-album")
    rejected_id = uuid4()
    now = clock.now()
    settings = world.settings.model_copy(update={"diary_ai_daily_limit": 2})
    monkeypatch.setattr(diary, "get_settings", lambda: settings)
    user_id = await create_user(world, levels={})
    denied_id = await create_user(world, telegram_id=103, access_days=None, levels={})

    async def reserve():
        try:
            async with session_factory.begin() as session:
                await diary.reserve_analysis(session, user_id, now, operation_id=str(operation_id))
        except diary.AnalysisConflict:
            return "conflict"
        return "reserved"

    assert sorted(await asyncio.gather(reserve(), reserve())) == ["conflict", "reserved"]
    async with session_factory.begin() as session:
        await diary.reserve_analysis(session, user_id, now)
        with pytest.raises(diary.AnalysisConflict):
            await diary.reserve_analysis(session, user_id, now, operation_id=str(operation_id))
        with pytest.raises(ValueError, match="дневной лимит"):
            await diary.reserve_analysis(session, user_id, now, operation_id=str(rejected_id))
        with pytest.raises(PermissionError):
            await diary.reserve_analysis(session, denied_id, now, operation_id=str(rejected_id))

    async with session_factory.begin() as session:
        assert await session.scalar(select(DiaryAnalysisUsage.count)) == 2
        assert list(await session.scalars(select(DiaryAnalysisOperation.operation_id))) == [operation_id]
        tomorrow = now + timedelta(days=1)
        await diary.reserve_analysis(session, user_id, tomorrow, operation_id=str(rejected_id))
        with pytest.raises(diary.AnalysisConflict):
            await diary.reserve_analysis(session, user_id, tomorrow, operation_id=str(operation_id))
        usage = await session.execute(select(DiaryAnalysisUsage.day, DiaryAnalysisUsage.count)
                                      .order_by(DiaryAnalysisUsage.day))
        assert usage.all() == [(now.date(), 2), (tomorrow.date(), 1)]


async def test_rollback_releases_key_and_quota(world, clock, session_factory):
    key = uuid4()
    user_id = await create_user(world, levels={})
    async with session_factory() as session:
        await diary.reserve_analysis(session, user_id, clock.now(), operation_id=str(key))
        await session.rollback()
    async with session_factory.begin() as session:
        await diary.reserve_analysis(session, user_id, clock.now(), operation_id=str(key))
        assert await session.scalar(select(DiaryAnalysisUsage.count)) == 1


@pytest.mark.parametrize("demo", [False, True], ids=["delete-data", "demo-reset"])
async def test_reset_clears_operation_and_preserves_owner_quota(world, clock, session_factory, demo):
    key = str(uuid4())
    owner_id = await create_user(world, levels={})
    other_id = await create_user(world, telegram_id=102, levels={})
    async with session_factory.begin() as session:
        await diary.reserve_analysis(session, owner_id, clock.now(), operation_id=key)
        await diary.reserve_analysis(session, other_id, clock.now(), operation_id=key)

    async with session_factory.begin() as session:
        assert await session.get(DiaryAnalysisOperation, (owner_id, UUID(key))) is not None
        if demo:
            await reset_student(session, owner_id, clock.now(), default_timezone="UTC")
        else:
            token = await request_deletion(session, owner_id, clock)
            assert await resolve_deletion(session, owner_id, token, clock, confirm=True, default_timezone="UTC")

    async with session_factory() as session:
        assert list(await session.scalars(select(DiaryAnalysisOperation.user_id))) == [other_id]
        usage = await session.execute(select(DiaryAnalysisUsage.user_id, DiaryAnalysisUsage.count))
        assert {user_id: count for user_id, count in usage} == {owner_id: 1, other_id: 1}
