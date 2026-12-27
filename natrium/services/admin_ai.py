"""Фоновое сохранение обезличенных результатов вызовов AI."""

import asyncio
import logging
from datetime import date

from sqlalchemy.pool import NullPool

from natrium.db import make_engine, make_session_factory
from natrium.models import AdminAiCall
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)
MAX_PENDING_WRITES = 16
WRITE_TIMEOUT = 3
_pending_writes: set[asyncio.Task[None]] = set()


async def _save(database_url: str, day: date, kind: str, state: str, model: str) -> None:
    engine = make_engine(database_url, poolclass=NullPool)
    try:
        async with asyncio.timeout(WRITE_TIMEOUT), make_session_factory(engine).begin() as session:
            session.add(AdminAiCall(day=day, kind=kind, state=state, model=model))
    finally:
        await engine.dispose()


async def _save_safely(database_url: str, day: date, kind: str, state: str, model: str) -> None:
    try:
        await _save(database_url, day, kind, state, model)
    except Exception as error:
        # Исключение может содержать DSN или параметры запроса.
        log.warning("Не удалось записать технический результат вызова AI: %s", describe_error(error))


def record_ai_call(database_url: str, day: date, kind: str, state: str, model: str) -> None:
    if len(_pending_writes) >= MAX_PENDING_WRITES:
        log.warning("Очередь учёта AI заполнена")
        return
    task = asyncio.create_task(_save_safely(database_url, day, kind, state, model))
    _pending_writes.add(task)
    task.add_done_callback(_pending_writes.discard)
