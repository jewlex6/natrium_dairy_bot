import asyncio
import logging
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from pydantic import SecretStr
from sqlalchemy import insert, text

from natrium import diary_api, poller_lock, runtime_guard, runtime_health
from natrium.admin import main as admin_main
from natrium.bot import main as bot_main
from natrium.bot.background import BackgroundJobs
from natrium.bot.telegram_io import send_text
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.runtime_guard import ServiceNotReady
from natrium.runtime_health import Heartbeat, job_status, record_tick_error
from natrium.runtime_logging import RuntimeLogFilter


async def test_poller_lock_refuses_second_connection_and_releases(engine, monkeypatch):
    monkeypatch.setattr(poller_lock, "LOCK_POLL_SECONDS", 0)
    async with poller_lock.hold_poller_lock(engine) as owner:
        with pytest.raises(ServiceNotReady, match="уже занята"):
            async with poller_lock.hold_poller_lock(engine):
                pytest.fail("второе соединение получило блокировку")
        assert await owner.scalar(poller_lock.HAS_LOCK, poller_lock.LOCK_KEYS)
    async with poller_lock.hold_poller_lock(engine) as owner:
        await owner.execute(text("SELECT pg_advisory_unlock_all()"))
        with pytest.raises(ServiceNotReady, match="Потеряна"):
            await asyncio.wait_for(poller_lock.watch_poller_lock(owner), 1)


async def test_second_bot_exits_before_background_or_telegram(engine, settings, monkeypatch):
    settings = settings.model_copy(update={"bot_token": SecretStr("123:synthetic")})
    monkeypatch.setattr(bot_main, "get_settings", lambda: settings)
    service = AsyncMock()
    monkeypatch.setattr(bot_main, "run_with_lock", service)
    async with poller_lock.hold_poller_lock(engine):
        with pytest.raises(ServiceNotReady, match="уже занята"):
            await bot_main.main()
    service.assert_not_awaited()


async def test_lock_loss_stops_polling_and_jobs(monkeypatch, tmp_path):
    running = asyncio.Event()
    done = asyncio.Event()
    dp = SimpleNamespace(stop_polling=AsyncMock(side_effect=done.set))
    jobs = SimpleNamespace(cancel=lambda: cancelled.append(True))
    cancelled = []

    async def work(engine, settings, dispatcher, background):
        assert dispatcher is dp and background is jobs
        running.set()
        await done.wait()

    async def watch(connection):
        await running.wait()
        raise ServiceNotReady("Потеряна блокировка poller")

    monkeypatch.setattr(bot_main, "build_dispatcher", lambda *args: dp)
    monkeypatch.setattr(bot_main, "make_session_factory", lambda engine: None)
    monkeypatch.setattr(bot_main, "BackgroundJobs", lambda heartbeat: jobs)
    monkeypatch.setattr(bot_main, "heartbeat_directory", lambda: tmp_path)
    monkeypatch.setattr(bot_main, "run_service", work)
    monkeypatch.setattr(bot_main, "watch_poller_lock", watch)
    with pytest.raises(ServiceNotReady, match="Потеряна"):
        await asyncio.wait_for(bot_main.run_with_lock(None, None, Settings(_env_file=None)), 1)
    dp.stop_polling.assert_awaited_once()
    assert cancelled == [True]


def test_admin_entrypoint_disables_request_logging(monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "argv", ["natrium-admin"])
    monkeypatch.setattr(admin_main.uvicorn, "run", lambda app, **kwargs: calls.append((app, kwargs)))
    admin_main.run()
    [(app, options)] = calls
    assert app == "natrium.admin.main:create_runtime_app"
    assert options["access_log"] is False and options["lifespan"] == "on"


async def test_bot_guard_runs_before_client_creation(monkeypatch):
    guard = AsyncMock(side_effect=ServiceNotReady("Блокировка запуска"))
    monkeypatch.setattr(bot_main, "assert_service_ready", guard)
    monkeypatch.setattr(bot_main, "make_bot", lambda *args: pytest.fail("создан клиент Telegram"))
    engine = object()
    with pytest.raises(ServiceNotReady):
        await bot_main.run_service(engine, Settings(_env_file=None), None, None)
    guard.assert_awaited_once_with(engine)


@pytest.mark.parametrize("module", [admin_main, diary_api])
async def test_web_guard_runs_before_app_startup(module, monkeypatch):
    engine = SimpleNamespace(dispose=AsyncMock())
    guard = AsyncMock(side_effect=ServiceNotReady("Блокировка запуска"))
    monkeypatch.setattr(module, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(module, "make_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(module, "assert_service_ready", guard)
    monkeypatch.setattr(module, "make_session_factory", lambda *args: pytest.fail("созданы сессии"))
    monkeypatch.setattr(module, "protect_runtime_logs", lambda: None)
    app = admin_main.create_runtime_app() if module is admin_main else diary_api.create_app()
    with pytest.raises(ServiceNotReady):
        async with app.router.lifespan_context(app):
            pytest.fail("запущен веб-сервис")
    guard.assert_awaited_once_with(engine)
    engine.dispose.assert_awaited_once()


async def test_demo_and_lazy_restore_gate(engine, settings, monkeypatch):
    monkeypatch.delenv("NATRIUM_RESTORE_REQUIRED", raising=False)
    monkeypatch.setattr(runtime_guard, "get_settings", lambda: settings.model_copy(update={"demo_mode": False}))
    # None в sys.modules делает даже попытку импорта ошибкой.
    monkeypatch.setitem(sys.modules, "natrium.services.recovery", None)
    await runtime_guard.assert_service_ready(engine)
    async with engine.begin() as connection:
        await connection.execute(insert(TelegramUser).values(telegram_id=246802468, is_demo=True))
    with pytest.raises(ServiceNotReady, match="демо-профили"):
        await runtime_guard.assert_service_ready(engine)

    monkeypatch.setattr(runtime_guard, "get_settings", lambda: settings.model_copy(update={"demo_mode": True}))
    await runtime_guard.assert_service_ready(engine)
    monkeypatch.setenv("NATRIUM_RESTORE_REQUIRED", "1")
    with pytest.raises(ServiceNotReady, match="сверка"):
        await runtime_guard.assert_service_ready(engine)
    recovery = ModuleType("natrium.services.recovery")
    recovery.assert_reconciled = AsyncMock()
    monkeypatch.setitem(sys.modules, recovery.__name__, recovery)
    await runtime_guard.assert_service_ready(engine)
    recovery.assert_reconciled.assert_awaited_once_with(engine)
    recovery.assert_reconciled.side_effect = RuntimeError("synthetic-secret")
    with pytest.raises(ServiceNotReady, match="сверка") as error:
        await runtime_guard.assert_service_ready(engine)
    assert "synthetic-secret" not in str(error.value)


async def test_heartbeat_probe_detects_handled_tick_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_health, "time", SimpleNamespace(time=lambda: 500.0))
    heartbeat = Heartbeat(tmp_path)
    finished = asyncio.Event()

    async def tick():
        record_tick_error()
        finished.set()

    heartbeat.write("checklists", "ok")
    assert runtime_health.main(["--directory", str(tmp_path)]) == 0
    assert job_status(tmp_path, "checklists", 120, 621) == "stale"
    jobs = BackgroundJobs(heartbeat)
    jobs.add_loop("checklists", tick, 60)
    jobs.start()
    try:
        await asyncio.wait_for(finished.wait(), 1)
        assert job_status(tmp_path, "checklists", 120, 500) == "error"
        assert heartbeat.last_success["checklists"] == 500
        assert runtime_health.main(["--directory", str(tmp_path)]) == 1
    finally:
        await jobs.stop()
    assert job_status(tmp_path, "checklists", 120, 500) == "stopped"


async def test_telegram_logs_and_delivery_error_have_no_private_values(caplog):
    token = "synthetic-secret"
    chat_id = 246802468
    body = "synthetic-body"
    method = SendMessage(chat_id=chat_id, text=body)
    bot = SimpleNamespace(send_message=AsyncMock(
        side_effect=TelegramNetworkError(method=method, message=f"{token} {chat_id} {body}"),
    ))
    result = await send_text(bot, chat_id, body)
    assert result.kind == "uncertain" and result.error == "TelegramNetworkError"
    assert all(value not in caplog.text for value in (token, str(chat_id), body))


def test_runtime_log_filter_strips_provider_payload_and_traceback():
    policy = RuntimeLogFilter()
    try:
        raise RuntimeError("synthetic-secret")
    except RuntimeError:
        error_info = sys.exc_info()
    for origin in ("aiogram.event", "uvicorn.error", "openai", "sqlalchemy.engine"):
        record = logging.LogRecord(origin, logging.ERROR, "", 1, "payload %s", ("synthetic-secret",), error_info)
        assert policy.filter(record)
        assert "synthetic-secret" not in logging.Formatter().format(record)
    access = logging.LogRecord("uvicorn.access", logging.INFO, "", 1, "/synthetic-id", (), None)
    assert not policy.filter(access)
