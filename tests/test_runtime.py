import asyncio
import logging
import sys
from datetime import UTC, datetime
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import F
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import Chat, Message, PhotoSize, Update
from pydantic import SecretStr
from sqlalchemy import insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from natrium import diary_api, poller_lock, runtime_guard, runtime_health
from natrium.admin import main as admin_main
from natrium.bot import errors as bot_errors
from natrium.bot import main as bot_main
from natrium.bot import middlewares
from natrium.bot.app import build_dispatcher
from natrium.bot.background import BackgroundJobs
from natrium.bot.telegram_io import send_text
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.runtime_guard import ServiceNotReady
from natrium.runtime_health import Heartbeat, job_status, record_tick_error
from natrium.runtime_logging import RuntimeLogFilter, describe_error
from tests.telegram import callback_update, command_update, make_bot, text_update, tg_user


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


async def test_lost_lock_keeps_the_reason(monkeypatch):
    monkeypatch.setattr(poller_lock, "LOCK_POLL_SECONDS", 0)
    connection = SimpleNamespace(invalidated=False, scalar=AsyncMock(side_effect=OSError("synthetic-secret")))
    with pytest.raises(ServiceNotReady) as error:
        await asyncio.wait_for(poller_lock.watch_poller_lock(connection), 1)
    message = runtime_guard.explain_not_ready(error.value)
    assert message.startswith("Потеряна блокировка poller: OSError в natrium/poller_lock.py")
    assert "synthetic-secret" not in message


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
    jobs = SimpleNamespace(cancel=lambda: cancelled.append(True), watch=lambda: asyncio.Event().wait())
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


SECRET_ID = 246802468


def secrets_of(user):
    return ("synthetic-secret", "СекретноеИмя", "тайный текст", "123456:TEST-token", str(user.id))


async def broken_world(session_factory, clock, settings):
    """Настоящий dispatcher: после обычного /start любое «тайный текст» и нажатие «boom» падают."""
    bot, rec = make_bot()
    dp = build_dispatcher(session_factory, clock, settings)
    user = tg_user(SECRET_ID, first_name="СекретноеИмя")
    await dp.feed_update(bot, command_update("/start", user))

    async def boom(event):
        raise RuntimeError(f"synthetic-secret СекретноеИмя тайный текст 123456:TEST-token {SECRET_ID}")

    dp.message.register(boom, F.text == "тайный текст")
    dp.callback_query.register(boom, F.data == "boom")
    rec.calls.clear()
    async with session_factory() as session:
        user_id = await session.scalar(select(TelegramUser.id))
    return bot, rec, dp, user, user_id


@pytest.mark.parametrize("kind", ["message", "callback_query"])
async def test_handler_error_is_logged_safely_and_answered(session_factory, clock, settings, caplog, kind):
    bot, rec, dp, user, user_id = await broken_world(session_factory, clock, settings)
    caplog.clear()
    update = text_update("тайный текст", user) if kind == "message" else callback_update("boom", user)
    await dp.feed_update(bot, update)

    [record] = [r for r in caplog.records if r.name == bot_errors.log.name]
    line = record.getMessage()
    assert f"{kind}, пользователь {user_id}: RuntimeError в natrium/bot/middlewares.py:" in line
    assert "test_runtime.py" in line and " boom" in line
    assert all(value not in caplog.text for value in secrets_of(user))
    if kind == "message":
        [reply] = rec.sent(SendMessage)
        assert (reply.chat_id, reply.text) == (SECRET_ID, "Не получилось сохранить, отправь ещё раз")
    else:
        [reply] = rec.sent(AnswerCallbackQuery)
        assert reply.text == "Не получилось сохранить, нажми ещё раз" and not rec.sent(SendMessage)


def message_update(user, chat_type="private", **kwargs):
    return Update(update_id=1, message=Message(
        message_id=1, date=datetime.now(UTC), chat=Chat(id=user.id, type=chat_type), from_user=user, **kwargs,
    ))


async def test_error_before_registration_answers_private_chat_only(
    session_factory, clock, settings, monkeypatch, caplog,
):
    bot, rec = make_bot()
    dp = build_dispatcher(session_factory, clock, settings)
    monkeypatch.setattr(middlewares, "register_user", AsyncMock(side_effect=OSError("synthetic-secret")))
    user = tg_user(SECRET_ID)
    await dp.feed_update(bot, message_update(user, "group", text="привет"))
    assert rec.calls == []
    await dp.feed_update(bot, message_update(user, text="привет"))
    [reply] = rec.sent(SendMessage)
    assert reply.text == bot_errors.MESSAGE_REPLY
    assert "пользователь —: OSError в natrium/bot/middlewares.py" in caplog.text
    assert "synthetic-secret" not in caplog.text

    rec.calls.clear()
    photo = [PhotoSize(file_id="f", file_unique_id="u", width=1, height=1)]
    for _ in range(3):
        await dp.feed_update(bot, message_update(user, photo=photo, media_group_id="album-21-2"))
    assert len(rec.sent(SendMessage)) == 1


def test_startup_error_has_type_and_place_without_text(monkeypatch):
    monkeypatch.setattr(bot_main, "protect_runtime_logs", lambda: None)

    def broken():
        raise RuntimeError("synthetic-secret")

    monkeypatch.setattr(bot_main, "get_settings", broken)
    with pytest.raises(SystemExit) as stop:
        bot_main.run()
    message = str(stop.value)
    assert message.startswith("Сбой запуска или работы бота: RuntimeError в natrium/bot/main.py:")
    assert "main (test_runtime.py:" in message and "synthetic-secret" not in message

    async def not_ready():
        try:
            raise ValueError("synthetic-secret")
        except ValueError:
            raise ServiceNotReady("Свой текст") from None

    monkeypatch.setattr(bot_main, "main", not_ready)
    with pytest.raises(SystemExit) as stop:
        bot_main.run()
    assert str(stop.value).startswith("Свой текст: ValueError в test_runtime.py:")
    assert "synthetic-secret" not in str(stop.value)


@pytest.mark.parametrize("module", [admin_main, diary_api])
async def test_web_startup_error_is_described(module, monkeypatch, caplog):
    monkeypatch.setattr(module, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(module, "make_engine", lambda *args, **kwargs: SimpleNamespace(dispose=AsyncMock()))
    monkeypatch.setattr(module, "assert_service_ready", AsyncMock(side_effect=KeyError("synthetic-secret")))
    monkeypatch.setattr(module, "protect_runtime_logs", lambda: None)
    app = admin_main.create_runtime_app() if module is admin_main else diary_api.create_app()
    with pytest.raises(KeyError):
        async with app.router.lifespan_context(app):
            pytest.fail("запущен веб-сервис")
    assert "KeyError в natrium/" in caplog.text and "synthetic-secret" not in caplog.text


async def test_diary_database_error_is_logged(caplog):
    handler = diary_api.create_app().exception_handlers[SQLAlchemyError]
    response = await handler(None, SQLAlchemyError("synthetic-secret"))
    assert response.status_code == 503
    assert "База недоступна для Mini App: SQLAlchemyError" in caplog.text and "synthetic-secret" not in caplog.text


def chained_error() -> Exception:
    try:
        try:
            raise KeyError("synthetic-secret")
        except KeyError:
            raise ValueError("synthetic-secret") from None
    except ValueError as error:
        try:
            raise RuntimeError("synthetic-secret") from error
        except RuntimeError as outer:
            return outer


def test_describe_error_follows_causes_without_values():
    described = describe_error(chained_error())
    assert [part.split()[0] for part in described.split(" ← ")] == ["RuntimeError", "ValueError", "KeyError"]
    assert "synthetic-secret" not in described and "/home/" not in described
    assert describe_error(OSError("synthetic-secret")) == "OSError"
    loop = ValueError()
    loop.__cause__ = loop
    assert describe_error(loop) == "ValueError"


@pytest.mark.parametrize("args", [("synthetic-secret", chained_error()), {"error": chained_error()}])
def test_library_record_keeps_logger_and_type(args):
    record = logging.LogRecord("aiogram.dispatcher", logging.ERROR, "", 1, "x", None, (None, None, None))
    record.args = args
    assert RuntimeLogFilter().filter(record)
    first = record.getMessage()
    assert first.startswith("Предупреждение или ошибка библиотеки aiogram.dispatcher: RuntimeError")
    assert RuntimeLogFilter().filter(record) and record.getMessage() == first
    assert "synthetic-secret" not in first


def test_own_record_with_exc_info_gets_description_once():
    error = chained_error()
    record = logging.LogRecord("natrium.bot", logging.ERROR, "", 1, "Сбой %s", ("шага",), (type(error), error, None))
    assert RuntimeLogFilter().filter(record) and RuntimeLogFilter().filter(record)
    text_out = logging.Formatter().format(record)
    assert text_out.startswith("Сбой шага: RuntimeError") and text_out.count("RuntimeError") == 1
    assert "synthetic-secret" not in text_out
