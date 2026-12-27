"""Единственное место запуска фоновых задач. Живёт в процессе бота (один экземпляр).

Этап 02 регистрирует здесь планировщик чек-листов и напоминаний через add_loop().
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from natrium.runtime_guard import ServiceNotReady
from natrium.runtime_health import Heartbeat, tick_failed
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)


class BackgroundJobs:
    def __init__(self, heartbeat: Heartbeat | None = None) -> None:
        self._heartbeat = heartbeat
        self._factories: list[tuple[str, Callable[[], Awaitable[None]], float]] = []
        self._tasks: list[asyncio.Task[None]] = []
        self._failed = asyncio.Event()
        self._failure: ServiceNotReady | None = None

    def add_loop(self, name: str, tick: Callable[[], Awaitable[None]], interval_seconds: float) -> None:
        """Периодический вызов tick(). Исключения логируются, цикл продолжается; кроме ServiceNotReady."""
        self._factories.append((name, tick, interval_seconds))

    async def _run(self, name: str, tick: Callable[[], Awaitable[None]], interval: float) -> None:
        while True:
            context_token = tick_failed.set(False)
            try:
                await tick()
            except asyncio.CancelledError:
                raise
            except ServiceNotReady as error:
                self._write_heartbeat(name, "error")
                self._failure = error
                self._failed.set()
                raise
            except Exception as error:
                log.error("Фоновая задача %s упала, повтор через %s с: %s", name, interval, describe_error(error))
                self._write_heartbeat(name, "error")
            else:
                self._write_heartbeat(name, "error" if tick_failed.get() else "ok")
            finally:
                tick_failed.reset(context_token)
            await asyncio.sleep(interval)

    def _write_heartbeat(self, name: str, status: str) -> None:
        if self._heartbeat is not None:
            try:
                self._heartbeat.write(name, status)
            except OSError as error:
                log.error("Не удалось записать heartbeat задачи %s: %s", name, describe_error(error))

    async def watch(self) -> None:
        """Ждёт аварию, после которой процесс должен завершиться, и пробрасывает её."""
        await self._failed.wait()
        raise self._failure

    def start(self) -> None:
        for name, tick, interval in self._factories:
            self._write_heartbeat(name, "starting")
            self._tasks.append(asyncio.create_task(self._run(name, tick, interval), name=f"job:{name}"))
        log.info("Фоновые задачи запущены: %s", [n for n, _, _ in self._factories] or "нет")

    def cancel(self) -> None:
        for task in self._tasks:
            task.cancel()

    async def stop(self) -> None:
        if not self._tasks:
            return
        self.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for name, _, _ in self._factories:
            self._write_heartbeat(name, "stopped")
