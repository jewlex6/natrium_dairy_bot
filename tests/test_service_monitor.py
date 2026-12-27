"""Этап 21.2: учёт простоев, предел прохода, сигнал наружу."""

import asyncio
import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from natrium import runtime_guard, runtime_health
from natrium.bot import main as bot_main
from natrium.bot import scheduler as scheduler_module
from natrium.bot import service_monitor
from natrium.bot.background import BackgroundJobs
from natrium.bot.scheduler import ChecklistScheduler
from natrium.bot.service_monitor import ServiceMonitor
from natrium.models import ServiceOutage, ServiceState
from natrium.runtime_guard import ServiceNotReady

TICK = timedelta(seconds=30)


def telegram(*, up: bool = True):
    return SimpleNamespace(get_me=AsyncMock(side_effect=None if up else OSError("synthetic-secret")))


def steps(result: bool = True):
    return SimpleNamespace(tick=AsyncMock(return_value=result))


@pytest.fixture
def make_monitor(session_factory, clock):
    def make(bot=None, scheduler=None, ping_url=None, sessions=None):
        return ServiceMonitor(bot or telegram(), sessions or session_factory, clock, scheduler or steps(), ping_url)

    return make


async def outages(session_factory) -> list[ServiceOutage]:
    async with session_factory() as session:
        return list((await session.scalars(select(ServiceOutage).order_by(ServiceOutage.id))).all())


async def state(session_factory) -> ServiceState | None:
    async with session_factory() as session:
        return await session.get(ServiceState, 1)


async def passes(monitor, clock, minutes: float) -> None:
    for _ in range(int(minutes * 2)):
        clock.advance(seconds=30)
        await monitor.tick()


async def test_first_pass_creates_no_outage(session_factory, clock, make_monitor):
    await make_monitor().tick()
    assert await outages(session_factory) == []
    assert (await state(session_factory)).last_ok_at == clock.now()


async def test_stopped_bot_is_one_outage(session_factory, clock, make_monitor):
    await make_monitor().tick()
    started = clock.now()
    clock.advance(minutes=10)
    ended = clock.now()
    restarted = make_monitor()
    await restarted.tick()
    await passes(restarted, clock, 2)
    [outage] = await outages(session_factory)
    assert (outage.reason, outage.started_at, outage.ended_at) == ("bot", started, ended)


async def test_telegram_outage_is_opened_during_failure_and_survives_restart(session_factory, clock, make_monitor):
    await make_monitor().tick()
    started = clock.now()
    down = make_monitor(bot=telegram(up=False))
    await passes(down, clock, 6)
    [outage] = await outages(session_factory)
    assert (outage.reason, outage.started_at, outage.ended_at) == ("telegram", started, None)

    restarted = make_monitor(bot=telegram(up=False))
    await passes(restarted, clock, 4)
    assert len(await outages(session_factory)) == 1

    clock.advance(seconds=30)
    await make_monitor().tick()
    [outage] = await outages(session_factory)
    assert outage.ended_at == clock.now()
    assert (await state(session_factory)).failure_reason is None


async def test_short_failure_is_not_recorded(session_factory, clock, make_monitor):
    await make_monitor().tick()
    await passes(make_monitor(bot=telegram(up=False)), clock, 4)
    clock.advance(seconds=30)
    await make_monitor().tick()
    assert await outages(session_factory) == []


async def test_slow_pass_is_not_outage(session_factory, clock, make_monitor):
    async def slow(**_):
        clock.advance(minutes=8)
        return True

    monitor = make_monitor(scheduler=SimpleNamespace(tick=slow))
    await monitor.tick()
    for _ in range(3):
        clock.advance(seconds=30)
        await monitor.tick()
    assert await outages(session_factory) == []


async def test_long_pass_without_telegram_keeps_the_reason(session_factory, clock, make_monitor):
    await make_monitor().tick()
    started = clock.now()

    async def slow(**_):
        clock.advance(minutes=12)
        return True

    clock.advance(seconds=30)
    await make_monitor(bot=telegram(up=False), scheduler=SimpleNamespace(tick=slow)).tick()
    clock.advance(seconds=30)
    await make_monitor().tick()
    [outage] = await outages(session_factory)
    assert (outage.reason, outage.started_at, outage.ended_at) == ("telegram", started, clock.now())


async def test_telegram_is_the_reason_when_a_step_fails_too(session_factory, clock, make_monitor):
    await make_monitor().tick()
    await passes(make_monitor(bot=telegram(up=False), scheduler=steps(False)), clock, 6)
    assert (await state(session_factory)).failure_reason == "telegram"
    [outage] = await outages(session_factory)
    assert outage.reason == "telegram"


async def test_outage_is_open_before_scheduler_steps(session_factory, clock, make_monitor):
    await make_monitor().tick()
    clock.advance(minutes=10)
    seen = []

    async def step(**_):
        seen.extend((row.reason, row.ended_at) for row in await outages(session_factory))
        return True

    await make_monitor(scheduler=SimpleNamespace(tick=step)).tick()
    assert seen == [("bot", None)]


def real_scheduler(session_factory, clock, settings):
    return ChecklistScheduler(telegram(), session_factory, clock, settings)


async def test_failed_step_is_scheduler_outage(session_factory, clock, settings, make_monitor, monkeypatch):
    await make_monitor().tick()
    monkeypatch.setattr(scheduler_module, "due_checklist_ids", AsyncMock(side_effect=OSError("synthetic-secret")))
    await passes(make_monitor(scheduler=real_scheduler(session_factory, clock, settings)), clock, 6)
    [outage] = await outages(session_factory)
    assert (outage.reason, outage.ended_at) == ("scheduler", None)


async def test_one_broken_student_is_not_outage(session_factory, clock, settings, make_monitor, monkeypatch):
    await make_monitor().tick()
    monkeypatch.setattr(scheduler_module, "due_checklist_ids", AsyncMock(return_value=[1]))
    broken = AsyncMock(side_effect=ValueError("synthetic-secret"))
    monkeypatch.setattr(scheduler_module, "close_checklist", broken)
    await passes(make_monitor(scheduler=real_scheduler(session_factory, clock, settings)), clock, 6)
    assert broken.await_count == 12
    assert await outages(session_factory) == []
    assert (await state(session_factory)).last_ok_at == clock.now()


async def test_state_failure_does_not_stop_scheduler(clock, make_monitor, caplog):
    scheduler = steps()
    broken = SimpleNamespace(begin=Mock(side_effect=OSError("synthetic-secret")))
    monitor = make_monitor(scheduler=scheduler, sessions=broken, ping_url="http://127.0.0.1:1/")
    monitor._ping = AsyncMock()
    context = runtime_health.tick_failed.set(False)
    try:
        await monitor.tick()
        assert runtime_health.tick_failed.get()
    finally:
        runtime_health.tick_failed.reset(context)
    scheduler.tick.assert_awaited_once()
    monitor._ping.assert_not_awaited()
    assert "Не записано состояние службы: OSError" in caplog.text and "synthetic-secret" not in caplog.text


async def test_hung_state_write_does_not_hold_the_scheduler(session_factory, make_monitor, monkeypatch, caplog):
    monkeypatch.setattr(service_monitor, "WRITE_LIMIT", 0.2)
    scheduler = steps()
    async with session_factory.begin() as blocker:
        await blocker.execute(text("LOCK TABLE service_state IN ACCESS EXCLUSIVE MODE"))
        await asyncio.wait_for(make_monitor(scheduler=scheduler).tick(), 5)
    scheduler.tick.assert_awaited_once()
    assert "Не записано состояние службы: TimeoutError" in caplog.text


async def test_failed_start_write_keeps_the_gap(session_factory, clock, make_monitor):
    await make_monitor().tick()
    clock.advance(minutes=10)
    calls = []

    def begin():
        calls.append(True)
        if len(calls) == 1:
            raise OSError
        return session_factory.begin()

    monitor = make_monitor(sessions=SimpleNamespace(begin=begin))
    await monitor.tick()
    clock.advance(seconds=30)
    await monitor.tick()
    assert [row.reason for row in await outages(session_factory)] == ["bot"]


async def test_only_one_open_outage(session_factory, clock):
    with pytest.raises(IntegrityError):
        async with session_factory.begin() as session:
            session.add_all([ServiceOutage(started_at=clock.now(), reason="bot") for _ in range(2)])


async def test_timeout_of_the_step_itself_is_not_a_hang(make_monitor):
    with pytest.raises(TimeoutError):
        await make_monitor(scheduler=SimpleNamespace(tick=AsyncMock(side_effect=TimeoutError))).tick()


async def test_swallowed_cancellation_is_still_a_hang(make_monitor, monkeypatch):
    monkeypatch.setattr(service_monitor, "TICK_LIMIT", 0.05)

    async def stubborn(**_):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return True

    with pytest.raises(ServiceNotReady, match="завис"):
        await asyncio.wait_for(make_monitor(scheduler=SimpleNamespace(tick=stubborn)).tick(), 2)


def fake_service(monkeypatch, settings, bot):
    monkeypatch.setattr(runtime_guard, "get_settings", lambda: settings)
    monkeypatch.setattr(bot_main, "make_bot", lambda *args: bot)
    stopped = asyncio.Event()

    async def poll(*args, **kwargs):
        await stopped.wait()

    return SimpleNamespace(
        resolve_used_update_types=lambda: [], start_polling=AsyncMock(side_effect=poll),
        stop_polling=AsyncMock(side_effect=stopped.set),
    )


async def test_hung_pass_stops_the_process(engine, session_factory, settings, monkeypatch, tmp_path, caplog):
    bot = SimpleNamespace(get_me=AsyncMock(), set_my_commands=AsyncMock(), session=SimpleNamespace(close=AsyncMock()))
    dp = fake_service(monkeypatch, settings, bot)

    async def hang(*args, **kwargs):
        await asyncio.Event().wait()

    armed = []
    monkeypatch.setattr(bot_main.faulthandler, "dump_traceback_later", lambda limit, **kw: armed.append(limit))
    monkeypatch.setattr(bot_main.faulthandler, "cancel_dump_traceback_later", lambda: armed.append("off"))
    monkeypatch.setattr(service_monitor, "TICK_LIMIT", 0.2)
    monkeypatch.setattr(scheduler_module, "due_checklist_ids", hang)
    monkeypatch.setattr(bot_main, "build_dispatcher", lambda *args: dp)
    monkeypatch.setattr(bot_main, "watch_poller_lock", hang)
    monkeypatch.setattr(bot_main, "heartbeat_directory", lambda: tmp_path)
    jobs = []
    monkeypatch.setattr(bot_main, "BackgroundJobs", lambda beat: jobs.append(BackgroundJobs(beat)) or jobs[0])

    with pytest.raises(ServiceNotReady, match="завис"):
        await asyncio.wait_for(bot_main.run_with_lock(engine, None, settings), 2)
    dp.stop_polling.assert_awaited_once()
    assert armed == [bot_main.HARD_LIMIT, "off"]
    assert (await state(session_factory)).failure_reason == "scheduler"
    [message] = [r.getMessage() for r in caplog.records if "завис" in r.getMessage()]
    assert "CancelledError в natrium/bot/scheduler.py" in message and "_close" in message


async def test_telegram_down_at_start_is_remembered(engine, session_factory, settings, monkeypatch):
    bot = SimpleNamespace(
        get_me=AsyncMock(side_effect=OSError("synthetic-secret")), session=SimpleNamespace(close=AsyncMock()),
    )
    dp = fake_service(monkeypatch, settings, bot)
    with pytest.raises(OSError):
        await bot_main.run_service(engine, settings, dp, BackgroundJobs())
    assert (await state(session_factory)).failure_reason == "telegram"
    bot.session.close.assert_awaited_once()


@pytest.fixture
async def receiver():
    server = SimpleNamespace(hits=[], status=200)

    async def handle(request):
        server.hits.append((request.method, request.query_string, await request.read()))
        return web.Response(status=server.status)

    app = web.Application()
    app.router.add_get("/synthetic-secret", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    server.url = f"http://127.0.0.1:{runner.addresses[0][1]}/synthetic-secret"
    yield server
    await runner.cleanup()


async def test_ping_only_after_healthy_pass_once_a_minute(clock, make_monitor, receiver):
    await make_monitor(bot=telegram(up=False), ping_url=receiver.url).tick()
    await make_monitor(scheduler=steps(False), ping_url=receiver.url).tick()
    assert receiver.hits == []
    monitor = make_monitor(ping_url=receiver.url)
    await monitor.tick()
    clock.advance(seconds=30)
    await monitor.tick()
    assert receiver.hits == [("GET", "", b"")]
    clock.advance(seconds=30)
    await monitor.tick()
    assert len(receiver.hits) == 2


@pytest.mark.parametrize("failure", ["status", "refused"])
async def test_ping_error_hides_address(make_monitor, receiver, caplog, failure):
    receiver.status = 500
    url = receiver.url if failure == "status" else "http://127.0.0.1:1/synthetic-secret"
    context = runtime_health.tick_failed.set(False)
    try:
        await make_monitor(ping_url=url).tick()
        assert not runtime_health.tick_failed.get()
    finally:
        runtime_health.tick_failed.reset(context)
    [record] = [r for r in caplog.records if r.name == service_monitor.log.name]
    assert record.levelno == logging.WARNING
    assert ("500" if failure == "status" else "ClientConnectorError") in record.getMessage()
    assert "synthetic-secret" not in caplog.text and "127.0.0.1" not in caplog.text
