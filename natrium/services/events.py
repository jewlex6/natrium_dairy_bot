"""Журнал событий пользователя (потребители — этапы 03–04). Запись идемпотентна по event_key."""

from datetime import date, datetime
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import UserEvent


async def record_event(
    session: AsyncSession,
    *,
    user_id: int,
    kind: str,
    event_key: str,
    occurred_at: datetime,
    report_date: date | None = None,
    assignment_id: int | None = None,
    checklist_id: int | None = None,
    line_id: int | None = None,
    payload: dict[str, Any] | None = None,
) -> bool:
    """INSERT ... ON CONFLICT (event_key) DO NOTHING. True — событие записано, False — уже было."""
    stmt = (
        insert(UserEvent)
        .values(
            user_id=user_id,
            kind=kind,
            event_key=event_key,
            report_date=report_date,
            assignment_id=assignment_id,
            checklist_id=checklist_id,
            line_id=line_id,
            payload=payload or {},
            occurred_at=occurred_at,
        )
        .on_conflict_do_nothing(index_elements=[UserEvent.event_key])
        .returning(UserEvent.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none() is not None
