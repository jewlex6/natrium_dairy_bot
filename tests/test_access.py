import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from natrium.models import AccessPeriod
from natrium.services.access import AccessError, get_access_status, grant_access
from natrium.services.users import TelegramIdentity, register_user


async def _user(session, clock, tid=1):
    u, created = await register_user(session, TelegramIdentity(telegram_id=tid, first_name="Тест"),
                                     now=clock.now(), default_timezone="Europe/Moscow")
    await session.commit()
    return u


async def test_register_is_idempotent(session, clock):
    u1, c1 = await register_user(session, TelegramIdentity(telegram_id=5), now=clock.now(), default_timezone="Europe/Moscow")
    u2, c2 = await register_user(session, TelegramIdentity(telegram_id=5, username="x"), now=clock.now(), default_timezone="Europe/Moscow")
    assert (c1, c2) == (True, False) and u1.id == u2.id and u2.username == "x"


async def test_grant_extend_renew(session, clock):
    u = await _user(session, clock)
    t0 = clock.now()
    assert (await get_access_status(session, u.id, now=t0)).state == "none"

    r1 = await grant_access(session, user_id=u.id, request_key="a" * 20, now=t0)
    assert r1.created and r1.period.kind == "grant"
    assert (r1.period.starts_at, r1.period.ends_at) == (t0, t0 + timedelta(days=28))
    assert r1.status.state == "active" and r1.status.ends_at == t0 + timedelta(days=28)

    # продление активного: +28 к дате окончания
    clock.advance(days=10)
    r2 = await grant_access(session, user_id=u.id, request_key="b" * 20, now=clock.now())
    assert r2.period.kind == "extend"
    assert r2.period.starts_at == t0 + timedelta(days=28)
    assert r2.status.ends_at == t0 + timedelta(days=56)

    # истёк → возобновление с текущего момента
    clock.set(t0 + timedelta(days=60))
    assert (await get_access_status(session, u.id, now=clock.now())).state == "expired"
    r3 = await grant_access(session, user_id=u.id, request_key="c" * 20, now=clock.now())
    assert r3.period.kind == "renew" and r3.period.starts_at == clock.now()
    assert r3.status.ends_at == clock.now() + timedelta(days=28)
    await session.commit()

    # ровно на границе ends_at доступ уже закрыт
    assert (await get_access_status(session, u.id, now=r3.period.ends_at)).state == "expired"


async def test_same_request_key_does_not_add_period(session, clock):
    u = await _user(session, clock)
    r1 = await grant_access(session, user_id=u.id, request_key="same-key-1234567890", now=clock.now())
    await session.commit()
    clock.advance(seconds=2)
    r2 = await grant_access(session, user_id=u.id, request_key="same-key-1234567890", now=clock.now())
    assert not r2.created and r2.period.id == r1.period.id
    assert await session.scalar(select(func.count()).select_from(AccessPeriod)) == 1


async def test_concurrent_double_submit_creates_one_period(session_factory, clock):
    async with session_factory() as s:
        u = await _user(s, clock)

    async def submit():
        async with session_factory() as s:
            r = await grant_access(s, user_id=u.id, request_key="double-click-key-0001", now=clock.now())
            await asyncio.sleep(0.05)  # держим блокировку, чтобы второй запрос реально ждал
            await s.commit()
            return r.created

    results = await asyncio.gather(submit(), submit())
    assert sorted(results) == [False, True]
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(AccessPeriod)) == 1


async def test_validation(session, clock):
    u = await _user(session, clock)
    with pytest.raises(AccessError):
        await grant_access(session, user_id=u.id, request_key="short", now=clock.now())
    with pytest.raises(AccessError):
        await grant_access(session, user_id=999, request_key="x" * 20, now=clock.now())
    with pytest.raises(AccessError):
        await grant_access(session, user_id=u.id, request_key="y" * 20, now=clock.now(), days=0)
