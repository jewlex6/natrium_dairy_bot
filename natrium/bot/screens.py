"""Сборка экранов бота из текстов БД. Без вызовов Telegram — удобно тестировать."""

from datetime import datetime, timedelta
from html import escape

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import Checklist, ProgramWeek, TelegramUser, UserProfile
from natrium.services.access import AccessStatus, format_access_end, get_access_status
from natrium.services.checklists import next_checklist_plan
from natrium.services.progression_rules import STAGE_END_WEEKS, stage_bounds
from natrium.services.schedule import Plan, format_time, local_today, zone
from natrium.services.texts import format_report_date, load_texts, render, text
from natrium.services.trainers import student_contact
from natrium.services.users import get_profile


async def user_timezone(session: AsyncSession, user: TelegramUser, settings: Settings) -> str:
    profile = await get_profile(session, user.id)
    return profile.timezone if profile else settings.default_timezone


async def access_status_text(
    session: AsyncSession, user_id: int, status: AccessStatus, tz: str, settings: Settings, *,
    include_contact: bool = True,
) -> str:
    state_key = f"access.{status.state}"
    contact, is_trainer = await student_contact(session, user_id, settings) if include_contact else (None, False)
    contact_key = "trainer.access_contact" if is_trainer else "access.contact_line"
    texts = await load_texts(session, [state_key, contact_key] if contact else [state_key])
    contact_line = ""
    if include_contact:
        if contact:
            contact_line = render(texts[contact_key], contact=contact).strip()
        else:
            contact_line = (
                "Чтобы получить, продлить или возобновить доступ, обратись к администратору программы "
                "через организатора, который пригласил тебя в бот."
            )
    ends_on = format_access_end(status.ends_at, tz) if status.ends_at else ""
    body = render(
        texts[state_key], ends_on=ends_on, raw={"contact_line": f"\n{contact_line}" if contact_line else ""},
    )
    if status.state == "none":
        # Эта строка присутствует в уже сохранённых шаблонах.
        body = body.replace("Пока можно посмотреть, как работает бот.", "").strip()
    if ends_on and escape(ends_on) not in body:
        label = "Доступ открыт до" if status.is_active else "Доступ закончился"
        body += f"\n{label} {escape(ends_on)}."
    if contact_line and contact_line not in body:
        body += f"\n{contact_line}"
    return body


def slot_within_access(plan: Plan, status: AccessStatus) -> bool:
    """Текущий активный период и его уже выданные смежные продления."""
    return status.is_active and status.ends_at is not None and plan.slot < status.ends_at


NO_SLOT_BEFORE_END = (
    "До окончания доступа следующего чек-листа по текущему расписанию не будет. "
    "После продления или возобновления программа продолжится с ближайшего доступного слота."
)


async def stage_timing_text(session: AsyncSession, user_id: int, status: AccessStatus) -> str:
    last_day = await session.scalar(select(func.max(Checklist.program_day_index)).where(Checklist.user_id == user_id))
    last_stage = await session.scalar(select(func.max(ProgramWeek.stage)).where(
        ProgramWeek.user_id == user_id, ProgramWeek.program_week.in_(STAGE_END_WEEKS),
    ))
    if last_stage and last_stage >= 5:
        return "Этап 5 завершён. Продолжай программу по своим уровням и поддерживай закреплённые привычки."
    stage = (last_stage or 0) + 1
    first_week, last_week = stage_bounds(stage)
    duration = 7 * (last_week - first_week + 1)
    end_day = 7 * last_week
    elapsed = max(0, (last_day or 0) - 7 * (first_week - 1))
    if elapsed == 0 and last_stage:
        return (
            f"Этап {last_stage} завершён. Следующий этап начнётся с выдачей следующего чек-листа."
            if status.is_active else
            f"Этап {last_stage} завершён. Следующий этап начнётся с первого чек-листа после возобновления доступа."
        )
    if elapsed >= duration:
        final_day_closed = await session.scalar(select(Checklist.closed_at).where(
            Checklist.user_id == user_id, Checklist.program_day_index == end_day,
        ))
        if final_day_closed is not None:
            return f"Выдано {duration} из {duration} программных дней этапа {stage}. Последний чек-лист закрыт."
        return f"Выдано {duration} из {duration} программных дней этапа {stage}. После закрытия {duration}-го чек-листа придут итог и опрос."
    body = f"Выдано {elapsed} из {duration} программных дней этапа {stage}. Итог и опрос придут после закрытия {duration}-го чек-листа."
    if not status.is_active:
        body += " Прогресс сохранён. Дни без выдачи не засчитываются."
        if elapsed == duration - 1:
            body += f" После возобновления в ближайший допустимый слот придёт чек-лист {duration}-го дня."
    return body


def describe_slot(slot: datetime, tz: str, now: datetime, *, relative: bool) -> str:
    """«сегодня в 8:30» / «завтра в 8:30» (relative) или «пт, 13 ноября в 8:30»."""
    local = slot.astimezone(zone(tz))
    today = local_today(now, tz)
    if relative and local.date() == today:
        day = "сегодня"
    elif relative and local.date() == today + timedelta(days=1):
        day = "завтра"
    else:
        day = format_report_date(local.date())
    return f"{day} в {format_time(local.time())}"


async def next_checklist_text(
    session: AsyncSession, user: TelegramUser, profile: UserProfile, *, now: datetime, settings: Settings,
    status: AccessStatus | None = None,
) -> str:
    """«Следующий чек-лист придёт … — за …» по алгоритму следующей даты; при неактивном доступе — статус доступа."""
    if status is None:
        status = await get_access_status(session, user.id, now=now)
    if not status.is_active:
        return await access_status_text(session, user.id, status, profile.timezone, settings)
    plan = await next_checklist_plan(session, user.id, now=now)
    if plan is None:
        return ""
    if not slot_within_access(plan, status):
        return NO_SLOT_BEFORE_END
    report = format_report_date(plan.report_date)
    if plan.action == "issue":
        return await text(session, "settings.next_now", report=report)
    when = describe_slot(plan.slot, profile.timezone, now, relative=False)
    return await text(session, "settings.next", when=when, report=report)
