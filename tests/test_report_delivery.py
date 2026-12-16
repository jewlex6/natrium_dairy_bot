import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from aiogram.methods import SendMessage
from sqlalchemy import delete, select

from natrium.bot.outbox_sender import flush_user_outbox
from natrium.bot.report_scheduler import ReportScheduler
from natrium.models import AccessPeriod, BotOutbox, UserProfile
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.diary import EntryWrite, save_entry
from natrium.services.nutrition import reports
from natrium.services.nutrition.report_delivery import REPORT_KIND, get_settings, prepare_report, set_settings
from natrium.services.progression_outbox import enqueue_message
from tests.factories import create_user
from tests.telegram import net_error, retry_after


@pytest.fixture
def scheduler(world, monkeypatch):
    monkeypatch.setattr("natrium.bot.report_scheduler.SEND_INTERVAL", 0)
    return ReportScheduler(world.bot, world.session_factory, world.clock)


async def _subscribe(world, *, telegram_id=777, timezone="UTC", time="20:00", access_days=28):
    user_id = await create_user(world, telegram_id=telegram_id, tz=timezone, levels={}, access_days=access_days)
    async with world.session_factory.begin() as session:
        await set_settings(session, user_id, True, time, world.clock.now())
    return user_id


async def _outbox(world):
    async with world.session_factory() as session:
        return (await session.scalars(
            select(BotOutbox).where(BotOutbox.kind == REPORT_KIND).order_by(BotOutbox.id),
        )).all()


async def _entry(world, user_id, grams, entry_id):
    async with world.session_factory.begin() as session:
        return await save_entry(session, user_id, EntryWrite(
            id=str(entry_id), date=world.clock.now().date().isoformat(), meal="Обед", name="Рис",
            grams=grams, per100={"kcal": 200, "protein": 5, "fat": 1, "carbs": 38},
        ))


async def test_settings_defaults_validation_isolation_and_transaction(world):
    first = await create_user(world, tz="Asia/Kathmandu", levels={})
    second = await create_user(world, telegram_id=778, tz="UTC", levels={})
    async with world.session_factory() as session:
        assert await get_settings(session, first) == {"enabled": False, "time": "20:00", "timezone": "Asia/Kathmandu"}
        for value in ("07:59", "23:00", "24:00", "8:00", "20:00:00", "20:00\n", "20:60"):
            with pytest.raises(ValueError):
                await set_settings(session, first, True, value, world.clock.now())
        assert await set_settings(session, first, True, "08:00", world.clock.now()) == {
            "enabled": True, "time": "08:00", "timezone": "Asia/Kathmandu",
        }
        await session.rollback()

    async with world.session_factory.begin() as session:
        assert not (await get_settings(session, first))["enabled"]
        await set_settings(session, first, True, "22:59", world.clock.now())
    async with world.session_factory() as session:
        assert (await get_settings(session, first))["time"] == "22:59"
        assert await get_settings(session, second) == {"enabled": False, "time": "20:00", "timezone": "UTC"}


async def test_report_clock_kathmandu_empty_day_and_no_duplicate(world, scheduler, monkeypatch):
    await _subscribe(world, timezone="Asia/Kathmandu")
    snapshot = AsyncMock(wraps=reports.snapshot)
    monkeypatch.setattr(reports, "snapshot", snapshot)
    world.clock.advance(hours=5, minutes=14, seconds=59)
    await scheduler.tick()
    assert not world.sends()

    world.clock.advance(seconds=1)
    concurrent = ReportScheduler(world.bot, world.session_factory, world.clock)
    await asyncio.gather(scheduler.tick(), concurrent.tick())
    await scheduler.tick()

    message, = world.sends()
    assert "в дневнике нет записей" in message.text
    assert "20:00 +0545" in message.text
    assert message.parse_mode is None
    assert snapshot.await_count == 1
    row, = await _outbox(world)
    assert row.state == "sent"
    assert row.ref_key.endswith(":2026-12-08")


async def test_evening_schedule_keeps_wall_time_through_dst(world, scheduler):
    world.clock.set(datetime(2026, 10, 31, 12, tzinfo=UTC))
    await _subscribe(world, timezone="America/New_York")
    world.clock.set(datetime(2026, 11, 1, 0, tzinfo=UTC))
    await scheduler.tick()
    assert "20:00 -0400" in world.sends()[0].text
    world.clock.advance(days=1, minutes=59)
    await scheduler.tick()
    assert len(world.sends()) == 1
    world.clock.advance(minutes=1)
    await scheduler.tick()
    assert len(world.sends()) == 2
    assert "20:00 -0500" in world.sends()[1].text


async def test_disabled_late_subscription_no_backfill_and_closed_access(world, scheduler):
    await create_user(world, telegram_id=776, tz="UTC", levels={})
    await _subscribe(world, telegram_id=778, access_days=None)
    world.clock.advance(hours=11, minutes=1)
    await _subscribe(world)
    await scheduler.tick()
    world.clock.advance(hours=12)
    await scheduler.tick()
    assert not await _outbox(world)
    world.clock.advance(hours=12)
    await scheduler.tick()
    assert [msg.chat_id for msg in world.sends()] == [777]
    assert [row.payload["date"] for row in await _outbox(world)] == ["2026-12-09"]


async def test_snapshot_and_claim_rollback_and_restart(world, scheduler, monkeypatch):
    user_id = await _subscribe(world)
    world.clock.advance(hours=11)
    original = reports.snapshot
    monkeypatch.setattr(reports, "snapshot", AsyncMock(side_effect=RuntimeError("interrupted snapshot")))
    async with world.session_factory() as session:
        with pytest.raises(RuntimeError, match="interrupted snapshot"):
            async with session.begin():
                await prepare_report(session, user_id, world.clock)
    assert not await _outbox(world)

    snapshot = AsyncMock(wraps=original)
    monkeypatch.setattr(reports, "snapshot", snapshot)
    entry_id = uuid4()
    await _entry(world, user_id, 50, entry_id)
    async with world.session_factory.begin() as session:
        outbox_id = await prepare_report(session, user_id, world.clock)
        assert outbox_id is not None
    assert not world.sends()
    await _entry(world, user_id, 100, entry_id)
    await world.new_scheduler().recover()
    await scheduler.tick()

    message, = world.sends()
    assert "Записей: 1" in message.text
    assert "100,0 ккал" in message.text
    assert "200,0 ккал" not in message.text
    assert snapshot.await_count == 1


@pytest.mark.parametrize("invalidated", ["unsubscribe", "schedule", "timezone", "access", "quiet", "tomorrow"])
async def test_rechecks_pending_report_before_send(world, scheduler, invalidated):
    user_id = await _subscribe(world)
    world.clock.advance(hours=11)
    await scheduler._prepare()
    async with world.session_factory.begin() as session:
        if invalidated == "unsubscribe":
            await set_settings(session, user_id, False, "20:00", world.clock.now())
        elif invalidated == "schedule":
            await set_settings(session, user_id, True, "19:00", world.clock.now())
        elif invalidated == "timezone":
            (await session.get(UserProfile, user_id)).timezone = "Europe/London"
        elif invalidated == "access":
            await session.execute(delete(AccessPeriod).where(AccessPeriod.user_id == user_id))
        elif invalidated == "quiet":
            world.clock.advance(hours=3)
        elif invalidated == "tomorrow":
            world.clock.advance(hours=12)
    await scheduler.tick()
    assert not world.sends()
    row, = await _outbox(world)
    assert row.state == "failed"


async def test_delete_data_removes_subscription_and_outbox_for_owner(world, scheduler):
    first = await _subscribe(world)
    second = await _subscribe(world, telegram_id=778)
    world.clock.advance(hours=11)
    await scheduler._prepare()

    async with world.session_factory.begin() as session:
        token = await request_deletion(session, first, world.clock)
        assert token is not None
        assert await resolve_deletion(session, first, token, world.clock, confirm=True, default_timezone="UTC")
    async with world.session_factory.begin() as session:
        assert not (await get_settings(session, first))["enabled"]
        assert (await get_settings(session, second))["enabled"]
        await set_settings(session, first, True, "21:00", world.clock.now())

    world.clock.advance(hours=1)
    await scheduler.tick()
    assert [msg.chat_id for msg in world.sends()] == [778]
    report, = await _outbox(world)
    assert report.user_id == second


async def test_provider_failure_is_uncertain_and_never_repeated(world, scheduler):
    await _subscribe(world)
    world.clock.advance(hours=11)
    world.rec.fail_next(SendMessage, net_error())
    await scheduler.tick()
    await world.new_scheduler().recover()
    await scheduler.tick()
    assert len(world.sends()) == 1
    assert not world.rec.timeline
    row, = await _outbox(world)
    assert row.state == "uncertain"


async def test_cancelled_transport_remains_uncertain_after_restart(world, scheduler):
    await _subscribe(world)
    world.clock.advance(hours=11)
    world.rec.fail_next(SendMessage, asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await scheduler.tick()
    row, = await _outbox(world)
    assert row.state == "sending"
    await world.new_scheduler().recover()
    await scheduler.tick()
    row, = await _outbox(world)
    assert row.state == "uncertain"
    assert len(world.sends()) == 1


async def test_429_reuses_same_snapshot_and_respects_delay(world, scheduler):
    await _subscribe(world)
    world.clock.advance(hours=11)
    world.rec.fail_next(SendMessage, retry_after(60))
    await scheduler.tick()
    await scheduler.tick()
    assert len(world.sends()) == 1
    first, = await _outbox(world)
    assert first.state == "pending"
    assert first.not_before == world.clock.now() + timedelta(minutes=1)
    world.clock.advance(minutes=1)
    await scheduler.tick()
    assert [msg.text for msg in world.sends()] == [first.body, first.body]
    assert len(world.rec.timeline) == 1


async def test_429_cannot_restore_revoked_snapshot(world, scheduler, monkeypatch):
    user_id = await _subscribe(world)
    world.clock.advance(hours=11)
    original = world.rec.make_request
    report_started = asyncio.Event()
    resume = asyncio.Event()

    async def rate_limited(bot, method, **kwargs):
        if not report_started.is_set():
            report_started.set()
            await resume.wait()
            raise retry_after(60)
        return await original(bot, method, **kwargs)

    monkeypatch.setattr(world.rec, "make_request", rate_limited)
    task = asyncio.create_task(scheduler.tick())
    try:
        await asyncio.wait_for(report_started.wait(), timeout=5)
        async with world.session_factory.begin() as session:
            await set_settings(session, user_id, False, "20:00", world.clock.now())
            await set_settings(session, user_id, True, "19:00", world.clock.now())
    finally:
        resume.set()
        await task
    world.clock.advance(minutes=1)
    await scheduler.tick()
    row, = await _outbox(world)
    assert row.state == "failed"
    assert not world.sends()


async def test_generic_outbox_can_send_during_blocked_report_transport(world, scheduler, monkeypatch):
    user_id = await _subscribe(world)
    world.clock.advance(hours=11)
    await scheduler._prepare()
    await flush_user_outbox(world.bot, world.session_factory, world.clock, user_id)
    await world.scheduler._outbox()
    assert not world.sends()
    async with world.session_factory.begin() as session:
        await enqueue_message(
            session, user_id=user_id, kind="offer", ref_key="test:generic", body="Чек-лист",
            not_before=world.clock.now(),
        )

    report_started = asyncio.Event()
    resume = asyncio.Event()
    original = world.rec.make_request

    async def slow_report(bot, method, **kwargs):
        if isinstance(method, SendMessage) and method.text.startswith("Отчёт"):
            report_started.set()
            await resume.wait()
        return await original(bot, method, **kwargs)

    monkeypatch.setattr(world.rec, "make_request", slow_report)
    task = asyncio.create_task(scheduler.tick())
    try:
        await asyncio.wait_for(report_started.wait(), timeout=5)
        await asyncio.wait_for(world.scheduler._outbox(), timeout=5)
        assert [msg.text for msg in world.sends()] == ["Чек-лист"]
    finally:
        resume.set()
        await task
    assert len(world.sends()) == 2
