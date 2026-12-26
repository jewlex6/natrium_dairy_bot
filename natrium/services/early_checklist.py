"""Досрочная выдача следующего чек-листа («Отправить сейчас» в Mini App).

Не чаще раза за локальный календарный день и только за уже наступивший отчётный день. Открытый чек-лист
остаётся один: незаполненный блокирует выдачу, заполненные закрываются обычным тиком планировщика, и только
после этого (и после закрытия недели) выдаётся следующий.

Сервис не вызывает Telegram и не коммитит. Порядок блокировок: профиль → награды → чек-листы.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Checklist, UserProfile
from natrium.services.access import get_access_status
from natrium.services.checklists import (
    is_onboarded, issue_checklist, next_checklist_plan, weeks_pending,
)
from natrium.services.rewards import get_rewards
from natrium.services.schedule import Plan, local_today

# requested — запрос ждёт выдачи; used — сегодня уже использовано; open — мешает незаполненный чек-лист;
# unavailable — прочие причины (объяснять ученику нечего).
Reason = Literal["requested", "used", "open", "unavailable"]


@dataclass(frozen=True)
class Availability:
    reason: Reason | None = None  # None — досрочная выдача доступна
    report_date: date | None = None  # за какой день придёт чек-лист (только если доступна)
    closes_current: bool = False  # заполненный открытый чек-лист будет закрыт при запросе


async def _lock_profile(session: AsyncSession, user_id: int) -> UserProfile | None:
    return await session.scalar(
        select(UserProfile).where(UserProfile.user_id == user_id).with_for_update()
        .execution_options(populate_existing=True)
    )


async def _early_plan(session: AsyncSession, profile: UserProfile, now: datetime) -> Plan | None:
    """Чек-лист, который можно выдать раньше слота (без учёта лимита и открытых чек-листов)."""
    status = await get_access_status(session, profile.user_id, now=now)
    if not status.is_active:
        return None
    plan = await next_checklist_plan(session, profile.user_id, now=now)
    if (plan is None or plan.action != "wait" or (status.ends_at is not None and plan.slot >= status.ends_at)
            or plan.report_date > local_today(now, profile.timezone)):
        return None
    return plan


async def availability(session: AsyncSession, user_id: int, *, now: datetime) -> Availability:
    profile = await session.get(UserProfile, user_id, populate_existing=True)
    if not is_onboarded(profile):
        return Availability("unavailable")
    assert profile is not None
    if profile.early_checklist_requested_at is not None:
        return Availability("requested")
    # Обе даты — в текущем поясе: смена пояса сама по себе новый день не открывает.
    used_at = profile.early_checklist_used_at
    if used_at is not None and local_today(used_at, profile.timezone) >= local_today(now, profile.timezone):
        return Availability("used")
    plan = await _early_plan(session, profile, now)
    if plan is None:
        return Availability("unavailable")
    opened = (await session.execute(
        select(Checklist.completed_at, Checklist.delivery_state)
        .where(Checklist.user_id == user_id, Checklist.closed_at.is_(None))
    )).all()
    if any(row.completed_at is None for row in opened):
        return Availability("open")
    if any(row.delivery_state in ("pending", "sending") for row in opened):
        return Availability("unavailable")
    return Availability(report_date=plan.report_date, closes_current=bool(opened))


async def request(session: AsyncSession, user_id: int, *, report_date: date, now: datetime) -> bool:
    """Ставит запрос на выдачу чек-листа за report_date. False — условия уже не выполняются."""
    profile = await _lock_profile(session, user_id)
    if profile is None:
        return False
    await get_rewards(session, user_id)  # порядок блокировок: профиль → награды → чек-листы
    current = await availability(session, user_id, now=now)
    if current.reason is not None or current.report_date != report_date:
        return False
    # Заполненные открытые чек-листы закроет ближайший тик по обычным правилам.
    await session.execute(
        update(Checklist)
        .where(Checklist.user_id == user_id, Checklist.closed_at.is_(None), Checklist.deadline_at > now)
        .values(deadline_at=now)
    )
    profile.early_checklist_requested_at = now
    profile.early_checklist_used_at = now
    await session.flush()
    return True


async def process(
    session: AsyncSession, user_id: int, *, now: datetime,
) -> Literal["idle", "waiting", "issued", "dropped"]:
    """Обработка запроса планировщиком. dropped — выдать уже нельзя: запрос снят, попытка возвращена."""
    profile = await _lock_profile(session, user_id)
    if profile is None or profile.early_checklist_requested_at is None:
        return "idle"
    opened = (await session.scalars(
        select(Checklist.created_at).where(Checklist.user_id == user_id, Checklist.closed_at.is_(None))
    )).all()
    # Чек-лист, выданный уже после запроса обычным порядком, заменяет досрочный.
    superseded = any(created > profile.early_checklist_requested_at for created in opened)
    if not superseded:
        if opened or await weeks_pending(session, user_id):
            return "waiting"
        if await _early_plan(session, profile, now) is not None:
            if await issue_checklist(session, user_id, now=now, early=True) is not None:
                profile.early_checklist_requested_at = None
                await session.flush()
                return "issued"
    profile.early_checklist_requested_at = None
    profile.early_checklist_used_at = None
    await session.flush()
    return "dropped"
