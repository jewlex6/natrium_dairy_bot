"""Учёт исправных проходов и простоев службы. Функции работают в транзакции вызывающего."""

from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, exists, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import ServiceOutage, ServiceState

OUTAGE_AFTER = timedelta(minutes=5)
EXCUSING_OUTAGE = timedelta(hours=1)  # столько простоя за срок чек-листа освобождает незаполненный день


def outage_between(since: datetime | ColumnElement[datetime], now: datetime) -> ColumnElement[bool]:
    """Условие: простой из журнала пересекается с промежутком от since (значение или столбец) до now."""
    return exists().where(
        ServiceOutage.started_at < now, or_(ServiceOutage.ended_at.is_(None), ServiceOutage.ended_at > since),
    )


async def outage_excuses(session: AsyncSession, since: datetime, deadline: datetime) -> bool:
    """Простои между since и deadline (уже прошедшим) в сумме от часа либо простой пришёлся на сам дедлайн."""
    total = timedelta()
    rows = await session.execute(select(ServiceOutage.started_at, ServiceOutage.ended_at)
                                 .where(ServiceOutage.started_at < deadline))
    for started, ended in rows:
        if ended is None or ended >= deadline:
            return True
        total += max(ended - max(started, since), timedelta())
    return total >= EXCUSING_OUTAGE


async def closing_must_wait(session: AsyncSession, now: datetime) -> bool:
    """Сбой идёт, но в журнал ещё не попал (для этого нужно 5 минут): закрывать дни рано, простой может их освободить.

    Простой открывает start_pass, а его порог отсчитан от начала пробы, которая может висеть: поэтому ждём с запасом.
    """
    state = await session.get(ServiceState, 1)
    if state is None or state.failure_at is None or state.last_ok_at is None:
        return False
    return now - state.last_ok_at <= 2 * OUTAGE_AFTER and await open_outage(session) is None


async def _lock_state(session: AsyncSession) -> ServiceState:
    await session.execute(insert(ServiceState).values(id=1).on_conflict_do_nothing())
    return await session.get(ServiceState, 1, with_for_update=True, populate_existing=True)


async def open_outage(session: AsyncSession) -> ServiceOutage | None:
    return await session.scalar(select(ServiceOutage).where(ServiceOutage.ended_at.is_(None)))


async def record_failure(session: AsyncSession, at: datetime, reason: str) -> None:
    state = await _lock_state(session)
    state.failure_at, state.failure_reason = at, reason


async def start_pass(session: AsyncSession, probe_at: datetime, *, telegram_ok: bool) -> None:
    """До шагов планировщика: открывает простой, если исправных проходов не было дольше порога."""
    state = await _lock_state(session)
    if not telegram_ok:
        state.failure_at, state.failure_reason = probe_at, "telegram"
    last_ok = state.last_ok_at
    if last_ok is None or probe_at - last_ok <= OUTAGE_AFTER or await open_outage(session) is not None:
        return
    # Свежего сбоя нет — значит, процесс просто не работал.
    recent = state.failure_at is not None and probe_at - state.failure_at <= OUTAGE_AFTER
    session.add(ServiceOutage(started_at=last_ok, reason=state.failure_reason if recent else "bot"))


async def finish_healthy_pass(session: AsyncSession, probe_at: datetime, now: datetime) -> None:
    state = await _lock_state(session)
    state.last_ok_at = now
    state.failure_at = state.failure_reason = None
    if (outage := await open_outage(session)) is not None:
        outage.ended_at = max(probe_at, outage.started_at)
