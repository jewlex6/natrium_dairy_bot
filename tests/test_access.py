import asyncio
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from natrium.models import AccessPeriod, AdminAuditEvent, BotOutbox
from natrium.services.access import (
    AccessError, access_history, get_access_status, get_access_statuses,
)
from natrium.services.students import change_term, make_student, remove_student
from natrium.services.users import TelegramIdentity, register_user


async def _user(session, clock, tid=1):
    u, _ = await register_user(session, TelegramIdentity(telegram_id=tid, first_name="Тест"),
                               now=clock.now(), default_timezone="Europe/Moscow")
    await session.commit()
    return u


async def test_register_is_idempotent(session, clock):
    u1, c1 = await register_user(session, TelegramIdentity(telegram_id=5), now=clock.now(), default_timezone="Europe/Moscow")
    u2, c2 = await register_user(session, TelegramIdentity(telegram_id=5, username="x"), now=clock.now(), default_timezone="Europe/Moscow")
    assert (c1, c2) == (True, False) and u1.id == u2.id and u2.username == "x"


async def test_student_term_remove_return(session, clock, settings):
    u = await _user(session, clock)
    t0 = clock.now()
    args = dict(admin_id=None, settings=settings)
    assert (await get_access_status(session, u.id, now=t0)).state == "none"

    assert await make_student(session, u.id, now=t0, ends_at=None, **args)
    status = await get_access_status(session, u.id, now=t0 + timedelta(days=4000))
    assert (status.state, status.ends_at, status.since) == ("active", None, t0)
    assert not await make_student(session, u.id, now=t0, ends_at=t0 + timedelta(days=1), **args)

    clock.advance(days=3)
    end = clock.now() + timedelta(days=5)
    await change_term(session, u.id, now=clock.now(), ends_at=end, **args)
    assert (await get_access_status(session, u.id, now=end - timedelta(seconds=1))).state == "active"
    expired = await get_access_status(session, u.id, now=end)  # ровно на границе доступ уже закрыт
    assert (expired.state, expired.ends_at, expired.text_state) == ("expired", end, "expired")
    with pytest.raises(AccessError):
        await change_term(session, u.id, now=end, ends_at=None, **args)
    assert not await remove_student(session, u.id, now=end, **args)

    await change_term(session, u.id, now=clock.now(), ends_at=None, **args)
    clock.advance(days=1)
    assert await remove_student(session, u.id, now=clock.now(), **args)
    removed = await get_access_status(session, u.id, now=clock.now())
    assert (removed.state, removed.ends_at, removed.text_state) == ("removed", clock.now(), "expired")

    # выдача и снятие в ту же секунду не падают
    assert await make_student(session, u.id, now=clock.now(), ends_at=None, **args)
    assert await remove_student(session, u.id, now=clock.now(), **args)
    assert await make_student(session, u.id, now=clock.now(), ends_at=None, **args)
    await session.commit()
    assert (await get_access_status(session, u.id, now=clock.now())).is_active
    history = await access_history(session, u.id)
    assert len(history) == 3 and history[0].ends_at is None
    actions = list(await session.scalars(select(AdminAuditEvent.action).order_by(AdminAuditEvent.id)))
    assert actions == [
        "access.grant", "access.term", "access.term", "access.remove",
        "access.grant", "access.remove", "access.grant",
    ]
    # из неотправленных остаётся только последнее сообщение о доступе
    assert await session.scalar(select(func.count()).select_from(BotOutbox)) == 1


async def test_statuses_for_many(session, clock, settings):
    a, b = await _user(session, clock, 1), await _user(session, clock, 2)
    await make_student(session, a.id, now=clock.now(), ends_at=None, admin_id=None, settings=settings)
    found = await get_access_statuses(session, [a.id, b.id], now=clock.now())
    assert [found[a.id].state, found[b.id].state] == ["active", "none"]


async def test_concurrent_make_student_creates_one_period(session_factory, clock, settings):
    async with session_factory() as s:
        u = await _user(s, clock)

    async def submit():
        async with session_factory() as s:
            made = await make_student(s, u.id, now=clock.now(), ends_at=None, admin_id=None, settings=settings)
            await asyncio.sleep(0.05)  # держим блокировку, чтобы второй запрос реально ждал
            await s.commit()
            return made

    assert sorted(await asyncio.gather(submit(), submit())) == [False, True]
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(AccessPeriod)) == 1
        assert await s.scalar(select(func.count()).select_from(BotOutbox)) == 1


async def test_validation(session, clock, settings):
    u = await _user(session, clock)
    args = dict(admin_id=None, settings=settings)
    with pytest.raises(AccessError):
        await make_student(session, 999, now=clock.now(), ends_at=None, **args)
    with pytest.raises(AccessError):
        await make_student(session, u.id, now=clock.now(), ends_at=clock.now(), **args)
    with pytest.raises(AccessError):
        await remove_student(session, 999, now=clock.now(), **args)
    with pytest.raises(AccessError):
        await make_student(session, u.id, now=clock.now().replace(tzinfo=None), ends_at=None, **args)
    assert await session.scalar(select(func.count()).select_from(AccessPeriod)) == 0
