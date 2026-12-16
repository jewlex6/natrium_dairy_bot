"""Подписка и атомарная подготовка одного вечернего среза на локальную дату."""

import re
from datetime import UTC, date, datetime, time as wall_time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.clock import Clock
from natrium.models import BotOutbox, NutritionReportSettings, UserProfile
from natrium.services.access import get_access_status
from natrium.services.progression_outbox import QUIET_FROM, QUIET_TO, enqueue_message
from natrium.services.users import get_profile, lock_telegram_user

REPORT_KIND = "nutrition_report"
DEFAULT_TIME = wall_time(20)
_TIME_PATTERN = re.compile(r"(?:0[89]|1[0-9]|2[0-2]):[0-5][0-9]")


def _response(settings: NutritionReportSettings | None, profile: UserProfile | None) -> dict:
    return {
        "enabled": settings.enabled if settings is not None else False,
        "time": (settings.delivery_time if settings is not None else DEFAULT_TIME).isoformat(timespec="minutes"),
        "timezone": profile.timezone if profile is not None else "UTC",
    }


async def get_settings(session: AsyncSession, user_id: int) -> dict:
    profile = await get_profile(session, user_id)
    settings = await session.get(NutritionReportSettings, user_id)
    return _response(settings, profile)


async def set_settings(session: AsyncSession, user_id: int, enabled: bool, time: str, now: datetime) -> dict:
    if not _TIME_PATTERN.fullmatch(time):
        raise ValueError("Время отчёта должно быть от 08:00 до 22:59 в формате ЧЧ:ММ")
    delivery_time = wall_time.fromisoformat(time)
    if await lock_telegram_user(session, user_id) is None:
        raise ValueError("Пользователь дневника не найден")
    profile = await get_profile(session, user_id, lock=True)
    settings = await session.get(NutritionReportSettings, user_id, populate_existing=True)
    if settings is None:
        settings = NutritionReportSettings(
            user_id=user_id, enabled=enabled, delivery_time=delivery_time, changed_at=now,
        )
        session.add(settings)
    elif (settings.enabled, settings.delivery_time) != (enabled, delivery_time):
        settings.enabled = enabled
        settings.delivery_time = delivery_time
        settings.changed_at = max(now, settings.changed_at + timedelta(microseconds=1))
        await session.execute(
            update(BotOutbox).where(
                BotOutbox.user_id == user_id, BotOutbox.kind == REPORT_KIND, BotOutbox.state == "pending",
            ).values(state="failed", last_error="report settings changed"),
        )
    await session.flush()
    return _response(settings, profile)


def due_day(settings: NutritionReportSettings, profile: UserProfile, now: datetime) -> str | None:
    if not settings.enabled:
        return None
    try:
        zone = ZoneInfo(profile.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    local = now.astimezone(zone)
    if not QUIET_TO <= local.time() < QUIET_FROM:
        return None
    day = local.date()
    revoked = profile.diary_sessions_revoked_at
    if revoked is not None and day <= revoked.astimezone(zone).date():
        return None
    # fold=0 выбирает первое наступление минуты, а при пропуске часа сдвигает её
    # вперёд на размер перехода. Сравниваем абсолютные моменты.
    scheduled = datetime.combine(day, settings.delivery_time, tzinfo=zone).astimezone(UTC)
    if not settings.changed_at <= scheduled <= now:
        return None
    return day.isoformat()


def report_ref(user_id: int, day: str) -> str:
    return f"{REPORT_KIND}:{user_id}:{day}"


def _schedule_payload(day: str, settings: NutritionReportSettings, profile: UserProfile) -> dict[str, str]:
    return {"date": day, "timezone": profile.timezone, "changed_at": settings.changed_at.astimezone(UTC).isoformat()}


async def prepare_report(session: AsyncSession, user_id: int, clock: Clock) -> int | None:
    """Вставка уникального задания и запись среза фиксируются одним commit вызывающего."""
    from natrium.services.nutrition.reports import snapshot

    if await lock_telegram_user(session, user_id) is None:
        return None
    profile = await get_profile(session, user_id, lock=True)
    settings = await session.get(NutritionReportSettings, user_id, populate_existing=True)
    if profile is None or settings is None:
        return None
    now = clock.now()
    day = due_day(settings, profile, now)
    if day is None or not (await get_access_status(session, user_id, now=now)).is_active:
        return None

    outbox_id = await enqueue_message(
        session, user_id=user_id, kind=REPORT_KIND, ref_key=report_ref(user_id, day),
        body="", not_before=now, payload=_schedule_payload(day, settings, profile),
    )
    if outbox_id is None:
        return None
    report = await snapshot(session, user_id, date.fromisoformat(day), now)
    await session.execute(update(BotOutbox).where(BotOutbox.id == outbox_id).values(body=report.text))
    return outbox_id


async def check_report_delivery(
    session: AsyncSession, user_id: int, outbox_id: int, clock: Clock,
) -> tuple[datetime, bool]:
    """Возвращает момент проверки и пригодность отчёта к захвату под блокировками."""
    if await lock_telegram_user(session, user_id) is None:
        return clock.now(), False
    profile = await get_profile(session, user_id, lock=True)
    settings = await session.get(NutritionReportSettings, user_id, populate_existing=True)
    now = clock.now()
    if profile is None or settings is None:
        return now, False
    day = due_day(settings, profile, now)
    if day is None:
        return now, False
    payload = await session.scalar(select(BotOutbox.payload).where(
        BotOutbox.id == outbox_id, BotOutbox.user_id == user_id, BotOutbox.kind == REPORT_KIND,
        BotOutbox.state == "pending", BotOutbox.ref_key == report_ref(user_id, day),
    ))
    if payload != _schedule_payload(day, settings, profile):
        return now, False
    return now, (await get_access_status(session, user_id, now=now)).is_active
