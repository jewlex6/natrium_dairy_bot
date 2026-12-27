"""Точка запуска бота: `natrium-bot` или `python -m natrium.bot`. Long polling, один процесс."""

import asyncio
import faulthandler
import logging
import sys
from contextlib import suppress

from aiogram import Dispatcher
from aiogram.types import BotCommand
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from natrium.bot.app import build_dispatcher
from natrium.bot.background import BackgroundJobs
from natrium.bot.checklist_message import stop_redraws
from natrium.bot.client import make_bot
from natrium.bot.scheduler import ChecklistScheduler
from natrium.bot.service_monitor import ServiceMonitor
from natrium.clock import SystemClock
from natrium.config import Settings, get_settings
from natrium.db import make_engine, make_session_factory
from natrium.poller_lock import hold_poller_lock, watch_poller_lock
from natrium.runtime_guard import ServiceNotReady, assert_service_ready, explain_not_ready
from natrium.runtime_health import JOB_NAMES, Heartbeat, heartbeat_directory
from natrium.runtime_logging import describe_error, protect_runtime_logs

log = logging.getLogger("natrium.bot")

UPDATE_LIMIT = 20  # столько апдейтов обрабатывается сразу, остальные ждут очереди
# По два соединения на апдейт (сессия хендлера и отправка очереди), остальное — блокировке poller,
# планировщику и отложенным правкам. С пулами Mini App и админки (по 15) укладывается в 100 у PostgreSQL.
POOL_SIZE = UPDATE_LIMIT * 2 + 5
HARD_LIMIT = 17 * 60  # больше TICK_LIMIT: сначала пробуем завершиться штатно


async def main() -> None:
    settings = get_settings()
    if settings.bot_token is None or not settings.bot_token.get_secret_value():
        raise ServiceNotReady("BOT_TOKEN не задан")

    engine = make_engine(settings.database_url, hide_parameters=True, pool_size=POOL_SIZE, max_overflow=0)
    try:
        async with hold_poller_lock(engine) as connection:
            await run_with_lock(engine, connection, settings)
    finally:
        await engine.dispose()


async def run_with_lock(engine: AsyncEngine, connection: AsyncConnection, settings: Settings) -> None:
    session_factory = make_session_factory(engine)
    clock = SystemClock()
    dp = build_dispatcher(session_factory, clock, settings)
    heartbeat = Heartbeat(heartbeat_directory())
    for name in JOB_NAMES:
        try:
            heartbeat.write(name, "starting")
        except OSError as error:
            log.error("Не удалось записать начальный heartbeat: %s", describe_error(error))
    jobs = BackgroundJobs(heartbeat)
    watcher = asyncio.create_task(watch_poller_lock(connection))
    failure = asyncio.create_task(jobs.watch())
    service = asyncio.create_task(run_service(engine, settings, dp, jobs))
    try:
        done, _ = await asyncio.wait((watcher, failure, service), return_when=asyncio.FIRST_COMPLETED)
        for alarm in (watcher, failure):
            if alarm in done:
                jobs.cancel()
                await alarm
        await service
    finally:
        watcher.cancel()
        failure.cancel()
        try:
            if not service.done():
                # stop_polling отменяет дочерние задачи aiogram. До polling отменяем только startup.
                try:
                    await dp.stop_polling()
                except RuntimeError:
                    service.cancel()
        finally:
            await asyncio.gather(watcher, failure, service, return_exceptions=True)


async def run_service(engine: AsyncEngine, settings: Settings, dp: Dispatcher, jobs: BackgroundJobs) -> None:
    await assert_service_ready(engine)
    if settings.telegram_api_base:
        log.warning("Используется переопределённый Bot API")
    bot = make_bot(settings)
    try:
        session_factory = make_session_factory(engine)
        clock = SystemClock()
        scheduler = ChecklistScheduler(bot, session_factory, clock, settings)
        ping = settings.health_ping_url.get_secret_value() if settings.health_ping_url else None
        monitor = ServiceMonitor(bot, session_factory, clock, scheduler, ping)
        try:
            await bot.get_me()
            await bot.set_my_commands([
                BotCommand(command="start", description="Начать и статус доступа"),
                BotCommand(command="checklist", description="Открыть чек-лист"),
                BotCommand(command="app", description="Открыть Натриум"),
                BotCommand(command="diary", description="Дневник питания"),
                BotCommand(command="food", description="Записать еду текстом"),
                BotCommand(command="delete_data", description="Удалить мои данные"),
            ])
        except Exception:
            # Docker перезапустит процесс; у простоя должна остаться верная причина.
            await monitor.record_failure("telegram")
            raise
        await scheduler.recover()

        async def tick() -> None:
            # Если заблокирован весь цикл событий, asyncio.timeout не сработает: процесс завершит faulthandler.
            faulthandler.dump_traceback_later(HARD_LIMIT, exit=True, file=sys.__stderr__)
            await monitor.tick()

        # В демо-окружении тик чаще: «Следующий день» и сценарии демо-панели срабатывают за ~10 с, а не за 30.
        jobs.add_loop("checklists", tick, 10 if settings.demo_mode else 30)
        jobs.start()
        log.info("Запущен poller")
        await dp.start_polling(
            bot, allowed_updates=dp.resolve_used_update_types(), close_bot_session=False, tasks_shutdown_timeout=0,
            tasks_concurrency_limit=UPDATE_LIMIT,
        )
    finally:
        await jobs.stop()
        faulthandler.cancel_dump_traceback_later()
        await stop_redraws()
        await bot.session.close()


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    protect_runtime_logs()
    with suppress(KeyboardInterrupt):
        try:
            asyncio.run(main())
        except ServiceNotReady as error:
            raise SystemExit(explain_not_ready(error)) from None
        except Exception as error:
            raise SystemExit(f"Сбой запуска или работы бота: {describe_error(error)}") from None


if __name__ == "__main__":
    run()
