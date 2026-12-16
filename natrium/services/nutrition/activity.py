"""Ручной журнал и итоговая норма на выбранный местный день.

HTTP-операции вызываются в транзакции с блокировкой владельца.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import ActivityEntry, NutritionGoalVersion
from natrium.services.diary import EntryWrite, parse_day
from natrium.services.nutrition import goals
from natrium.services.nutrition.calculator import DAILY_METHOD, round_whole
from natrium.services.nutrition.meals import Nutrients

Kind = Literal["strength", "run", "walk", "bike", "swim", "hiit", "other"]
Intensity = Literal["light", "moderate", "hard"]
Mode = Literal["none", "manual", "average", "daily"]
MANUAL_SOURCE = "manual"

# Колонки light, moderate, hard. Коэффициенты ambal-daily-v1.
MET_V1 = {
    "strength": ("3.5", "5", "6"),
    "run": ("8", "9.8", "11"),
    "walk": ("3.5", "4.3", "5"),
    "bike": ("6", "8", "10"),
    "swim": ("6", "7", "9"),
    "hiit": ("8", "8", "8"),
    "other": ("5", "6", "7"),
}
INTENSITY_INDEX = {"light": 0, "moderate": 1, "hard": 2}
CREDIT_V1 = {"cut": Decimal("0.50"), "maintain": Decimal("0.75"), "gain": Decimal("0.90")}
MAX_BONUS_V1 = 1500


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class InvalidDay(ValueError):
    pass


class VersionRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    version: int = Field(ge=0, lt=2**63)


class Training(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    kind: Kind
    minutes: int = Field(ge=1, le=600)
    intensity: Intensity


class Write(VersionRequest, Training):
    date: Annotated[str, AfterValidator(EntryWrite.valid_date)]


class Entry(Training):
    id: UUID
    version: int
    source: Literal["manual"] = "manual"
    date: date


class Day(BaseModel):
    date: date
    today: date
    dailyAvailable: bool
    mode: Mode
    baseGoals: Nutrients | None
    bonusKcal: int
    goals: Nutrients | None
    reason: str
    entries: list[Entry]


def selected_day(value: str, today: date) -> date:
    try:
        day = parse_day(value)
    except ValueError as error:
        raise InvalidDay("Укажите дату в формате ГГГГ-ММ-ДД") from error
    if day > today:
        raise InvalidDay("Можно выбрать сегодня или прошедшую дату")
    return day


def as_entry(row: ActivityEntry) -> Entry:
    return Entry(id=row.id, source=row.source, version=row.version, date=row.local_date, **row.data)


async def put(session: AsyncSession, user_id: int, entry_id: UUID, data: Write, today: date) -> Entry:
    day = selected_day(data.date, today)
    values = data.model_dump(exclude={"version", "date"})
    row = await session.get(ActivityEntry, (user_id, MANUAL_SOURCE, entry_id))
    if row is None:
        if data.version != 0:
            raise NotFound
        row = ActivityEntry(
            user_id=user_id, source=MANUAL_SOURCE, id=entry_id, version=1, local_date=day, data=values,
        )
        session.add(row)
        return as_entry(row)
    if row.data is None:
        raise Conflict
    if data.version == row.version - 1 and day == row.local_date and values == row.data:
        return as_entry(row)
    if data.version != row.version:
        raise Conflict
    row.version += 1
    row.local_date = day
    row.data = values
    return as_entry(row)


async def delete(session: AsyncSession, user_id: int, entry_id: UUID, version: int) -> None:
    row = await session.get(ActivityEntry, (user_id, MANUAL_SOURCE, entry_id))
    if row is None:
        raise NotFound
    if row.data is None and version == row.version - 1:
        return
    if row.data is None or row.version != version:
        raise Conflict
    # Сохраняем идентификатор для защиты от отложенного повтора создания.
    row.version += 1
    row.local_date = None
    row.data = None


def bonus_v1(entries: list[Entry], *, weight_kg: float, goal: str) -> int:
    with localcontext(prec=28, rounding=ROUND_HALF_UP):
        weight = Decimal(str(weight_kg))
        credit = CREDIT_V1[goal]
        total = 0
        for entry in entries:
            met = Decimal(MET_V1[entry.kind][INTENSITY_INDEX[entry.intensity]])
            # Делим сразу на 600, чтобы округлить до десятков без промежуточного округления минут.
            total += round_whole((met - 1) * weight * entry.minutes * credit / 600) * 10
        return min(total, MAX_BONUS_V1)


def add_bonus_v1(base: Nutrients, bonus: int) -> Nutrients:
    with localcontext(prec=28, rounding=ROUND_HALF_UP):
        fat, carbs = Decimal(str(base.fat)), Decimal(str(base.carbs))
        energy = 9 * fat + 4 * carbs
        if bonus and energy:
            tenth = Decimal("0.1")
            fat += (bonus * fat / energy).quantize(tenth)
            carbs += (bonus * carbs / energy).quantize(tenth)
        return Nutrients(kcal=base.kcal + bonus, protein=base.protein, fat=float(fat), carbs=float(carbs))


def breakdown(
    version: NutritionGoalVersion | None, entries: list[Entry],
) -> tuple[Mode, Nutrients | None, int, Nutrients | None, str]:
    if version is None:
        return "none", None, 0, None, "На эту дату нет цели питания. Тренировки можно записывать."
    base = Nutrients.model_validate(version.data)
    if version.source == "manual":
        return "manual", base, 0, base, "Цель задана вручную. Тренировки её не меняют."
    if version.method != DAILY_METHOD:
        return "average", base, 0, base, "Обычные шаги и недельные тренировки уже учтены в средней норме."
    context = version.activity_context
    if context is None:
        # Возможен после отката схемы с потерей исторического контекста.
        return "daily", base, 0, base, "Исторические данные для поправки недоступны. Показана базовая норма."
    bonus = bonus_v1(entries, weight_kg=context["weight_kg"], goal=context["goal"])
    if bonus:
        reason = f"Обычные шаги учтены в базе. Тренировки за этот день добавили {bonus} ккал."
        if bonus == MAX_BONUS_V1:
            reason += " Достигнут дневной лимит поправки."
    else:
        reason = "Обычные шаги учтены в базе. Поправка за тренировки этого дня — 0 ккал."
    return "daily", base, bonus, add_bonus_v1(base, bonus), reason


async def for_day(
    session: AsyncSession, user_id: int, day: date, today: date, *, daily_available: bool,
) -> Day:
    version = await goals.get_goal_version(session, user_id, day)
    rows = await session.scalars(
        select(ActivityEntry)
        .where(
            ActivityEntry.user_id == user_id,
            ActivityEntry.source == MANUAL_SOURCE,
            ActivityEntry.local_date == day,
        )
        .order_by(ActivityEntry.id)
    )
    entries = [as_entry(row) for row in rows]
    mode, base, bonus, effective, reason = breakdown(version, entries)
    return Day(
        date=day, today=today, dailyAvailable=daily_available, mode=mode,
        baseGoals=base, bonusKcal=bonus, goals=effective, reason=reason, entries=entries,
    )
