"""Учёт исправных проходов и простоев службы. Функции работают в транзакции вызывающего."""

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import ServiceOutage, ServiceState

OUTAGE_AFTER = timedelta(minutes=5)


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
