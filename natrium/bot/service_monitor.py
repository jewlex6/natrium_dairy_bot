"""Обёртка прохода планировщика: связь с Telegram, учёт простоев, предел времени и сигнал наружу.

Только для рабочего процесса: тесты и стенд гоняют сам планировщик на перемотанных часах.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import aiohttp
from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.scheduler import ChecklistScheduler
from natrium.clock import Clock
from natrium.runtime_guard import ServiceNotReady
from natrium.runtime_health import record_tick_error
from natrium.runtime_logging import describe_error
from natrium.services import service_state

log = logging.getLogger(__name__)

TICK_LIMIT = 15 * 60
WRITE_LIMIT = 10  # запись состояния не должна висеть вместе с базой и задерживать чек-листы
PROBE_TIMEOUT = 10
PING_TIMEOUT = 10
PING_INTERVAL = timedelta(minutes=1)


class ServiceMonitor:
    def __init__(
        self, bot: Bot, session_factory: async_sessionmaker[AsyncSession], clock: Clock,
        scheduler: ChecklistScheduler, ping_url: str | None = None,
    ) -> None:
        self.bot = bot
        self.session_factory = session_factory
        self.clock = clock
        self.scheduler = scheduler
        self.ping_url = ping_url
        self._pinged_at: datetime | None = None

    async def tick(self) -> None:
        probe_at = self.clock.now()
        telegram_ok = await self._probe()
        started = await self._write(
            lambda s: service_state.start_pass(s, probe_at, telegram_ok=telegram_ok)
        )
        steps_ok = await self._run_scheduler(telegram_ok)
        # Время сбоя — по концу прохода: после долгого прохода причина, замеченная в начале, уже устарела бы.
        if not telegram_ok:
            await self.record_failure("telegram")
        elif not steps_ok:
            await self.record_failure("scheduler")
        # Без записи в начале прохода простой мог не открыться: успех не отмечаем, чтобы не стереть разрыв.
        elif started and await self._write(
            lambda s: service_state.finish_healthy_pass(s, probe_at, self.clock.now())
        ):
            await self._ping()

    async def record_failure(self, reason: str) -> None:
        """Best effort: сбой записи только попадает в журнал."""
        await self._write(lambda s: service_state.record_failure(s, self.clock.now(), reason))

    async def _probe(self) -> bool:
        try:
            await self.bot.get_me(request_timeout=PROBE_TIMEOUT)
        except Exception as error:  # noqa: BLE001 — любой сбой значит, что Telegram не ответил
            record_tick_error()
            log.warning("Telegram не отвечает: %s", describe_error(error))
            return False
        return True

    async def _write(self, change: Callable[[AsyncSession], Awaitable[None]]) -> bool:
        try:
            async with asyncio.timeout(WRITE_LIMIT), self.session_factory.begin() as session:
                await change(session)
        except Exception as error:  # noqa: BLE001 — учёт простоев не должен останавливать планировщик
            record_tick_error()
            log.error("Не записано состояние службы: %s", describe_error(error))
            return False
        return True

    async def _run_scheduler(self, telegram_ok: bool) -> bool:
        limit = asyncio.timeout(TICK_LIMIT)
        try:
            async with limit:
                passed = await self.scheduler.tick(telegram_ok=telegram_ok)
        except TimeoutError as error:
            if not limit.expired():
                raise
            # Место зависания — в traceback отмены, которую asyncio.timeout превратил в TimeoutError.
            await self._abort(error.__cause__ or error)
        if limit.expired():  # шаг проглотил отмену, и проход «закончился» сам
            await self._abort(TimeoutError())
        return passed

    async def _abort(self, error: BaseException) -> None:
        log.error("Проход планировщика завис: %s", describe_error(error))
        await self.record_failure("scheduler")
        raise ServiceNotReady("Проход планировщика завис")

    async def _ping(self) -> None:
        now = self.clock.now()
        if not self.ping_url or (self._pinged_at is not None and now - self._pinged_at < PING_INTERVAL):
            return
        self._pinged_at = now
        try:
            timeout = aiohttp.ClientTimeout(total=PING_TIMEOUT)
            async with aiohttp.ClientSession(timeout=timeout) as http, http.get(self.ping_url) as response:
                if not 200 <= response.status < 300:
                    log.warning("Сигнал внешнему сервису не принят: ответ %s", response.status)
        except Exception as error:  # noqa: BLE001 — адрес секретен, в журнал идут только тип и место
            log.warning("Сигнал внешнему сервису не ушёл: %s", describe_error(error))
