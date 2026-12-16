"""Состояние демо-ученика (таблица demo_states) и сводка для демо-панели."""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Checklist, DemoState


async def get_state(session: AsyncSession, user_id: int) -> DemoState | None:
    return await session.scalar(
        select(DemoState).where(DemoState.user_id == user_id).execution_options(populate_existing=True)
    )


async def set_state(session: AsyncSession, user_id: int, now: datetime, **values) -> None:
    """Создаёт или обновляет строку demo_states (переданные поля; updated_at — now)."""
    stmt = insert(DemoState).values(user_id=user_id, updated_at=now, **values)
    await session.execute(stmt.on_conflict_do_update(
        index_elements=[DemoState.user_id], set_={"updated_at": now, **values}))


@dataclass(frozen=True)
class PanelState:
    scenario: str | None
    prepared_at: datetime | None
    program_week: int | None
    program_day: int | None
    open_report_date: date | None  # открытый чек-лист (не закрыт, дедлайн впереди)
    next_day_requested_at: datetime | None
    last_note: str | None


async def panel_state(session: AsyncSession, user_id: int, now: datetime) -> PanelState:
    state = await get_state(session, user_id)
    last = (await session.execute(
        select(Checklist.program_week, Checklist.week_day).where(Checklist.user_id == user_id)
        .order_by(Checklist.program_day_index.desc()).limit(1)
    )).first()
    open_date = await session.scalar(
        select(func.min(Checklist.report_date)).where(
            Checklist.user_id == user_id, Checklist.closed_at.is_(None), Checklist.deadline_at > now)
    )
    return PanelState(
        scenario=state.scenario if state else None, prepared_at=state.prepared_at if state else None,
        program_week=last.program_week if last else None, program_day=last.week_day if last else None,
        open_report_date=open_date,
        next_day_requested_at=state.next_day_requested_at if state else None,
        last_note=state.last_note if state else None,
    )
