import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, select

from natrium.models import AccessPeriod, TelegramUser
from natrium.services.access import AccessError, format_access_end, get_access_statuses, grant_access
from natrium.services.users import TelegramIdentity, register_user


async def _student(session, now, telegram_id):
    user, _ = await register_user(
        session, TelegramIdentity(telegram_id=telegram_id), now=now, default_timezone="America/New_York",
    )
    return user.id


@pytest.mark.parametrize(
    ("start", "expected_end", "label"),
    [
        (datetime(2026, 3, 7, 12, 34, 56), datetime(2026, 3, 8, 17, 34, 56, tzinfo=UTC),
         "08.03.2026 13:34:56 (America/New_York, UTC-0400)"),
        (datetime(2026, 10, 31, 12, 34, 56), datetime(2026, 11, 1, 16, 34, 56, tzinfo=UTC),
         "01.11.2026 11:34:56 (America/New_York, UTC-0500)"),
    ],
)
async def test_day_is_24_hours_even_if_input_is_local_and_crosses_dst(session, start, expected_end, label):
    zone = ZoneInfo("America/New_York")
    local = start.replace(tzinfo=zone)
    user_id = await _student(session, local.astimezone(UTC), 2001)
    result = await grant_access(session, user_id=user_id, request_key="dst-test-period-01", now=local, days=1)
    assert result.period.starts_at == local.astimezone(UTC)
    assert result.period.ends_at == expected_end
    assert format_access_end(result.period.ends_at, zone.key) == label
    assert format_access_end(result.period.ends_at, "UTC") == f"{expected_end:%d.%m.%Y %H:%M:%S} (UTC, UTC+0000)"
    status = (await get_access_statuses(session, [user_id], now=expected_end.astimezone(zone)))[user_id]
    assert (status.state, status.ends_at) == ("expired", expected_end)


async def test_chain_expiry_replay_and_renew_are_distinct(session, clock):
    now = clock.now()
    uid = await _student(session, now, 2002)
    other = await _student(session, now, 2003)
    at = timedelta(days=1)
    before = await get_access_statuses(session, [uid, other], now=now)
    assert all((status.state, status.ends_at) == ("none", None) for status in before.values())

    first = await grant_access(session, user_id=uid, request_key="stage16-chain-one", now=now, days=1)
    last_minute = now + at - timedelta(minutes=1)
    second = await grant_access(session, user_id=uid, request_key="stage16-chain-two", now=last_minute, days=1)
    third = await grant_access(session, user_id=uid, request_key="stage16-chain-three", now=last_minute, days=1)
    assert [r.period.kind for r in (first, second, third)] == ["grant", "extend", "extend"]
    assert first.period.ends_at == second.period.starts_at == now + at
    assert second.period.ends_at == third.period.starts_at == now + 2 * at
    assert third.status.ends_at == third.period.ends_at == now + 3 * at
    for boundary in (second.period.starts_at, third.period.starts_at):
        status = (await get_access_statuses(session, [uid], now=boundary))[uid]
        assert (status.state, status.ends_at) == ("active", third.period.ends_at)

    final_end = third.period.ends_at
    replay = await grant_access(session, user_id=uid, request_key="stage16-chain-one", now=final_end, days=0)
    assert not replay.created
    assert (replay.period.id, replay.period.kind, replay.period.days) == (first.period.id, "grant", 1)
    assert (replay.status.state, replay.status.ends_at) == ("expired", final_end)
    with pytest.raises(AccessError, match="другого пользователя"):
        await grant_access(session, user_id=other, request_key="stage16-chain-one", now=final_end)

    resumed_at = final_end + timedelta(days=2, seconds=47)
    renewed = await grant_access(session, user_id=uid, request_key="stage16-chain-four", now=resumed_at, days=1)
    assert (renewed.period.kind, renewed.period.starts_at) == ("renew", resumed_at)
    assert (renewed.status.state, renewed.status.ends_at) == ("active", resumed_at + at)
    assert len((await session.scalars(select(AccessPeriod))).all()) == 4


async def test_distinct_keys_with_reversed_timestamps_append_without_backdating(session_factory, clock):
    earlier = clock.now()
    later = earlier + timedelta(seconds=1)
    async with session_factory() as session:
        uid = await _student(session, earlier, 2006)
        first = await grant_access(session, user_id=uid, request_key="stage16-later-lock-first", now=later, days=1)
        await session.commit()

    async with session_factory() as session:
        second = await grant_access(session, user_id=uid, request_key="stage16-earlier-lock-last", now=earlier, days=2)
        assert first.created and second.created
        assert (first.period.kind, second.period.kind) == ("grant", "extend")
        assert first.period.starts_at == later
        assert first.period.ends_at == second.period.starts_at == later + timedelta(days=1)
        assert second.period.ends_at == later + timedelta(days=3)
        assert (second.status.state, second.status.ends_at) == ("expired", second.period.ends_at)
        replay = await grant_access(session, user_id=uid, request_key="stage16-later-lock-first", now=earlier)
        assert not replay.created and replay.period.id == first.period.id
        assert replay.status == second.status
        for boundary in (later, second.period.starts_at):
            status = (await get_access_statuses(session, [uid], now=boundary))[uid]
            assert (status.state, status.ends_at) == ("active", second.period.ends_at)
        assert len((await session.scalars(select(AccessPeriod))).all()) == 2


async def test_cross_user_key_race_keeps_losing_transaction_usable(engine, session_factory, clock):
    now = clock.now()
    key = "stage16-concurrent-key"
    async with session_factory() as winner:
        first = await _student(winner, now, 2004)
        second = await _student(winner, now, 2005)
        await winner.commit()
        await grant_access(winner, user_id=first, request_key=key, now=now)
        attempted_insert = asyncio.Event()

        def on_execute(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO access_periods"):
                attempted_insert.set()

        async def contend():
            async with session_factory() as loser:
                user = await loser.get(TelegramUser, second)
                user.is_demo = True
                with pytest.raises(AccessError, match="другого пользователя"):
                    await grant_access(loser, user_id=second, request_key=key, now=now)
                retry = await grant_access(loser, user_id=second, request_key=key + "-retry", now=now)
                assert retry.created and retry.period.kind == "grant"
                await loser.commit()

        event.listen(engine.sync_engine, "before_cursor_execute", on_execute)
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(contend())
                async with asyncio.timeout(10):
                    await attempted_insert.wait()
                await winner.commit()
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", on_execute)

    async with session_factory() as session:
        rows = dict((await session.execute(select(AccessPeriod.request_key, AccessPeriod.user_id))).all())
        assert rows == {key: first, key + "-retry": second}
        assert (await session.get(TelegramUser, second)).is_demo
