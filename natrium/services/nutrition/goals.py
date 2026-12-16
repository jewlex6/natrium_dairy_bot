"""Версии норм, предпросмотр и применение в транзакции вызывающего кода.

Записи сериализуются блокировкой TelegramUser до обращения к этому модулю.
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import DiaryGoals, NutritionGoalVersion, NutritionProfile
from natrium.services.diary import Nutrients
from natrium.services.nutrition.calculator import DAILY_METHOD, METHOD, METHOD_BY_MODE, Mode, calculate_targets
from natrium.services.nutrition.profile import Profile

Source = Literal["manual", "calculated"]


class ConflictError(Exception):
    """Версия анкеты, нормы или методики устарела."""


class CalculationError(Exception):
    """Для анкеты нет результата расчёта."""


class HistoryItem(BaseModel):
    effectiveDate: date
    goals: Nutrients


class State(BaseModel):
    profile: Profile | None
    version: int
    goalVersion: int
    goals: Nutrients | None
    source: Source | None
    history: list[HistoryItem]


class Preview(BaseModel):
    version: int
    goalVersion: int
    method: str
    goals: Nutrients
    current: Nutrients | None
    pal: float


async def get_goal_version(session: AsyncSession, user_id: int, day: date) -> NutritionGoalVersion | None:
    return await session.scalar(
        select(NutritionGoalVersion)
        .where(NutritionGoalVersion.user_id == user_id, NutritionGoalVersion.effective_date <= day)
        .order_by(NutritionGoalVersion.effective_date.desc(), NutritionGoalVersion.version.desc())
        .limit(1)
    )


async def get_goals(session: AsyncSession, user_id: int, day: date) -> Nutrients | None:
    row = await get_goal_version(session, user_id, day)
    return Nutrients.model_validate(row.data) if row is not None else None


async def get_state(session: AsyncSession, user_id: int, day: date) -> State:
    profile = await session.get(NutritionProfile, user_id)
    rows = await session.scalars(
        select(NutritionGoalVersion)
        .where(NutritionGoalVersion.user_id == user_id)
        .order_by(NutritionGoalVersion.effective_date, NutritionGoalVersion.version)
    )
    history: dict[date, HistoryItem] = {}
    active = None
    goal_version = 0
    for row in rows:
        item = HistoryItem(effectiveDate=row.effective_date, goals=Nutrients.model_validate(row.data))
        history[row.effective_date] = item
        goal_version = max(goal_version, row.version)
        if row.effective_date <= day:
            active = row

    return State(
        profile=Profile.model_validate(profile.data) if profile else None,
        version=profile.version if profile else 0,
        goalVersion=goal_version,
        goals=history[active.effective_date].goals if active else None,
        source=active.source if active else None,
        history=list(history.values()),
    )


async def save_profile(
    session: AsyncSession, user_id: int, day: date, profile: Profile, version: int,
) -> State:
    row = await session.get(NutritionProfile, user_id)
    if version != (row.version if row else 0):
        raise ConflictError
    if row is None:
        session.add(NutritionProfile(user_id=user_id, version=1, data=profile.model_dump()))
    else:
        row.version += 1
        row.data = profile.model_dump()
    await session.flush()
    return await get_state(session, user_id, day)


def calculate(profile: Profile | None, mode: Mode = "average") -> tuple[Nutrients, float]:
    if profile is None:
        raise CalculationError("Сначала сохраните анкету")
    try:
        targets, pal = calculate_targets(profile, mode)
    except ValueError as error:
        raise CalculationError(str(error)) from error
    return Nutrients.model_validate(targets), float(pal)


async def preview(
    session: AsyncSession, user_id: int, day: date, version: int,
    mode: Mode = "average", *, daily_available: bool = False,
) -> Preview:
    if mode == "daily" and not daily_available:
        raise CalculationError("Дневная норма с поправкой за тренировки сейчас недоступна")
    state = await get_state(session, user_id, day)
    if version != state.version:
        raise ConflictError
    goals, pal = calculate(state.profile, mode)
    return Preview(
        version=version, goalVersion=state.goalVersion, method=METHOD_BY_MODE[mode],
        goals=goals, current=state.goals, pal=pal,
    )


async def append_goal(
    session: AsyncSession, user_id: int, day: date, version: int, goals: Nutrients,
    *, source: Source, method: str | None = None, profile_version: int | None = None,
    activity_context: dict | None = None,
) -> None:
    data = goals.model_dump()
    session.add(NutritionGoalVersion(
        user_id=user_id, version=version, effective_date=day, source=source,
        method=method, profile_version=profile_version, data=data, activity_context=activity_context,
    ))
    stmt = insert(DiaryGoals).values(user_id=user_id, data=data)
    await session.execute(stmt.on_conflict_do_update(
        index_elements=[DiaryGoals.user_id], set_={"data": stmt.excluded.data},
    ))
    await session.flush()


async def save_manual(
    session: AsyncSession, user_id: int, day: date, goals: Nutrients, expected_version: int | None,
) -> Nutrients:
    latest_version = await session.scalar(
        select(NutritionGoalVersion.version)
        .where(NutritionGoalVersion.user_id == user_id)
        .order_by(NutritionGoalVersion.version.desc())
        .limit(1)
    ) or 0
    if expected_version is not None and expected_version != latest_version:
        raise ConflictError
    await append_goal(session, user_id, day, latest_version + 1, goals, source="manual")
    return goals


async def confirm(
    session: AsyncSession, user_id: int, day: date, version: int, goal_version: int, method: str,
    *, daily_available: bool = False,
) -> State:
    state = await get_state(session, user_id, day)
    if version != state.version or method not in (METHOD, DAILY_METHOD):
        raise ConflictError
    if goal_version != state.goalVersion:
        if goal_version + 1 == state.goalVersion:
            latest = await session.get(NutritionGoalVersion, (user_id, state.goalVersion))
            if (
                latest is not None and latest.source == "calculated"
                and latest.profile_version == version and latest.method == method
            ):
                return state
        raise ConflictError
    mode: Mode = "daily" if method == DAILY_METHOD else "average"
    if mode == "daily" and not daily_available:
        raise CalculationError("Дневная норма с поправкой за тренировки сейчас недоступна")
    goals, _ = calculate(state.profile, mode)
    context = None
    if mode == "daily" and state.profile is not None:
        context = state.profile.model_dump(include={"weight_kg", "goal"})
    await append_goal(
        session, user_id, day, goal_version + 1, goals,
        source="calculated", method=method, profile_version=version,
        activity_context=context,
    )
    return await get_state(session, user_id, day)
