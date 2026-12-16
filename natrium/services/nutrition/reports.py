"""Сводки по сохранённым приёмам пищи и снимок дневного отчёта."""

import re
from calendar import monthrange
from collections import defaultdict
from datetime import UTC, date, datetime
from math import fsum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import get_settings
from natrium.models import UserProfile
from natrium.services import diary
from natrium.services.nutrition import activity
from natrium.services.nutrition.meals import METRICS, Nutrients, portion_totals


class InvalidPeriod(ValueError):
    pass


class DaySummary(BaseModel):
    date: date
    entries: int
    totals: Nutrients | None


class Calendar(BaseModel):
    month: str
    today: date
    days: list[DaySummary]
    filledDays: int
    periodDays: int
    average: Nutrients | None


class Report(DaySummary):
    goals: Nutrients | None
    asOf: datetime
    text: str


def _month_start(month: str) -> date:
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}", month):
        try:
            return date.fromisoformat(f"{month}-01")
        except ValueError:
            pass
    raise InvalidPeriod("Укажите месяц в формате ГГГГ-ММ")


async def _days(
    session: AsyncSession, user_id: int, start: date, end: date,
) -> list[DaySummary]:
    entries = await diary.list_entries(session, user_id, start=start, end=end)
    by_day: dict[str, list[dict[str, float]]] = defaultdict(list)
    for entry in entries:
        by_day[entry.date].append(portion_totals(entry.items))

    days = []
    for ordinal in range(start.toordinal(), end.toordinal() + 1):
        day = date.fromordinal(ordinal)
        portions = by_day.get(day.isoformat(), [])
        totals = Nutrients(**{key: fsum(p[key] for p in portions) for key in METRICS}) if portions else None
        days.append(DaySummary(date=day, entries=len(portions), totals=totals))
    return days


async def calendar(session: AsyncSession, user_id: int, month: str, now: datetime) -> Calendar:
    """Читает весь период одним запросом к дневнику. Блокировку владельца держит вызывающий."""
    start = _month_start(month)
    today = date.fromisoformat(await diary.local_today(session, user_id, now))
    end = min(today, start.replace(day=monthrange(start.year, start.month)[1]))
    days = await _days(session, user_id, start, end) if start <= end else []
    filled = [day.totals for day in days if day.totals is not None]
    average = (
        Nutrients(**{key: fsum(getattr(total, key) for total in filled) / len(filled) for key in METRICS})
        if filled else None
    )
    return Calendar(month=month, today=today, days=days, filledDays=len(filled), periodDays=len(days), average=average)


def _macros(values: Nutrients) -> str:
    kcal, protein, fat, carbs = (f"{getattr(values, key):.1f}".replace(".", ",") for key in METRICS)
    return f"{kcal} ккал · Б {protein} г · Ж {fat} г · У {carbs} г"


async def snapshot(session: AsyncSession, user_id: int, day: date, now: datetime) -> Report:
    """Снимает отчёт под блокировкой владельца, которую держит вызывающий. now — aware UTC."""
    timezone = await session.scalar(select(UserProfile.timezone).where(UserProfile.user_id == user_id))
    try:
        as_of = now.astimezone(ZoneInfo(timezone or get_settings().default_timezone))
    except (ZoneInfoNotFoundError, ValueError):
        as_of = now.astimezone(UTC)
    today = as_of.date()
    if day > today:
        raise InvalidPeriod("Можно выбрать сегодня или прошедшую дату")

    summary, = await _days(session, user_id, day, day)
    target = await activity.for_day(session, user_id, day, today, daily_available=False)
    lines = [f"Отчёт о питании за {day:%d.%m.%Y}"]
    if summary.totals is None:
        lines.append("За этот день в дневнике нет записей.")
    else:
        lines.extend((f"Записей: {summary.entries}", f"По сохранённым записям: {_macros(summary.totals)}"))
    if target.goals is not None:
        lines.append(f"Норма на этот день: {_macros(target.goals)}")
    else:
        lines.append("На эту дату нет цели питания.")
    lines.append(f"Срез от {as_of:%d.%m.%Y %H:%M %z}")
    return Report(**summary.model_dump(), goals=target.goals, asOf=as_of, text="\n".join(lines))
