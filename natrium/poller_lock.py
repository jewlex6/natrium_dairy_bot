"""Сессионная блокировка poller на отдельном соединении PostgreSQL."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from natrium.runtime_guard import ServiceNotReady

LOCK_POLL_SECONDS = 2
LOCK_QUERY_TIMEOUT = 5
# Два int32 для варианта advisory lock с objsubid = 2 в pg_locks.
LOCK_KEYS = {"namespace": 0x4E415452, "purpose": 0x504F4C4C}
TRY_LOCK = text("SELECT pg_try_advisory_lock(:namespace, :purpose)")
HAS_LOCK = text("""
    SELECT EXISTS (
        SELECT FROM pg_catalog.pg_locks
        WHERE locktype = 'advisory' AND pid = pg_backend_pid()
          AND database = (SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database())
          AND classid = :namespace AND objid = :purpose AND objsubid = 2
          AND mode = 'ExclusiveLock' AND granted
    )
""")


@asynccontextmanager
async def hold_poller_lock(engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    async with engine.connect() as connection:
        try:
            async with asyncio.timeout(LOCK_QUERY_TIMEOUT):
                await connection.execution_options(isolation_level="AUTOCOMMIT")
                acquired = await connection.scalar(TRY_LOCK, LOCK_KEYS)
            if not acquired:
                raise ServiceNotReady("Блокировка poller уже занята")
            yield connection
        finally:
            # Закрываем физическое соединение, в том числе после неясного результата try_lock.
            await connection.invalidate()


async def watch_poller_lock(connection: AsyncConnection) -> None:
    cause = None
    while True:
        await asyncio.sleep(LOCK_POLL_SECONDS)
        try:
            async with asyncio.timeout(LOCK_QUERY_TIMEOUT):
                if connection.invalidated or not await connection.scalar(HAS_LOCK, LOCK_KEYS):
                    break
        except Exception as error:
            cause = error
            break
    raise ServiceNotReady("Потеряна блокировка poller") from cause
