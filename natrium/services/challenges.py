"""Мини-челленджи недели: по одному на направление.

Челлендж читается из уровня ученика при каждом показе, поэтому правка в админке видна сразу.
Выполненный хранит свои текст и очки в отметке и больше не меняется.
"""
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, ChallengeCompletion, Direction, DirectionWeek, LevelChallenge
from natrium.services.events import record_event
from natrium.services.rewards import award
from natrium.services.rewards_rules import POINTS

WEEKS = (1, 2)
DEFAULT_POINTS = POINTS["challenge"]
MAX_POINTS = 1000


@dataclass(frozen=True)
class ChallengeInfo:
    week: int
    direction: str
    emoji: str
    title: str
    text: str | None  # None — на этой неделе челленджа нет
    points: int
    completed: bool
    level_id: int | None


async def _assignments(session: AsyncSession, user_id: int, week: int) -> dict[str, Assignment]:
    """Назначения недели: зафиксированные в direction_weeks, для остальных направлений — действующие."""
    current = (await session.scalars(
        select(Assignment).where(
            Assignment.user_id == user_id, Assignment.status.in_(("active", "scheduled")),
            Assignment.starts_program_week <= week,
            Assignment.closes_at_week.is_(None) | (Assignment.closes_at_week > week),
        ).order_by(Assignment.starts_program_week, Assignment.id)
        .execution_options(populate_existing=True)
    )).all()
    fixed = (await session.scalars(
        select(Assignment).join(DirectionWeek, DirectionWeek.assignment_id == Assignment.id)
        .where(DirectionWeek.user_id == user_id, DirectionWeek.program_week == week)
        .execution_options(populate_existing=True)
    )).all()
    return {a.direction_code: a for a in (*current, *fixed)}  # позднее в списке — главнее


async def challenges_for_week(session: AsyncSession, user_id: int, week: int) -> list[ChallengeInfo]:
    """Челленджи недели в порядке направлений, пропуски — с text=None."""
    if week < 1:
        return []
    assignments = await _assignments(session, user_id, week)
    places = {
        (row.level_id, row.week): row for row in await session.scalars(
            select(LevelChallenge).where(LevelChallenge.level_id.in_([a.level_id for a in assignments.values()]))
            .execution_options(populate_existing=True))
    }
    done = {
        row.direction_code: row for row in await session.scalars(
            select(ChallengeCompletion).where(
                ChallengeCompletion.user_id == user_id, ChallengeCompletion.program_week == week))
    }
    result = []
    for direction in await session.scalars(select(Direction).order_by(Direction.position)):
        completion = done.get(direction.code)
        if completion is not None:
            text, points, level_id = completion.text, completion.points, completion.level_id
        else:
            text, points, level_id = None, DEFAULT_POINTS, None
            if (a := assignments.get(direction.code)) is not None:
                level_id = a.level_id
                place = places.get((level_id, (week - a.starts_program_week) % len(WEEKS) + 1))
                if place is not None:
                    text, points = place.text, place.points
        result.append(ChallengeInfo(
            week, direction.code, direction.emoji, direction.title, text, points, completion is not None, level_id))
    return result


async def current_challenges(session: AsyncSession, user_id: int) -> list[ChallengeInfo]:
    from natrium.services.progression import latest_week
    return await challenges_for_week(session, user_id, await latest_week(session, user_id))


@dataclass(frozen=True)
class ChallengeResult:
    status: str  # ok | already | unavailable
    week: int
    direction: str


async def complete_challenge(
    session: AsyncSession, user_id: int, week: int, direction: str, now: datetime,
) -> ChallengeResult:
    """Отметить можно текущую и прошлую неделю."""
    from natrium.services.progression import latest_week, lock_profile
    await lock_profile(session, user_id)
    current = await latest_week(session, user_id)
    challenge = None
    if week in (current, current - 1):
        challenge = next(
            (c for c in await challenges_for_week(session, user_id, week) if c.direction == direction), None)
    if challenge is None or challenge.text is None:
        return ChallengeResult("unavailable", week, direction)
    new_id = None if challenge.completed else await session.scalar(insert(ChallengeCompletion).values(
        user_id=user_id, program_week=week, direction_code=direction, level_id=challenge.level_id,
        text=challenge.text, points=challenge.points, completed_at=now,
    ).on_conflict_do_nothing(index_elements=[
        ChallengeCompletion.user_id, ChallengeCompletion.program_week, ChallengeCompletion.direction_code,
    ]).returning(ChallengeCompletion.id))
    if new_id is None:
        return ChallengeResult("already", week, direction)
    payload = {"week": week, "direction": direction, "points": challenge.points}
    await record_event(session, user_id=user_id, kind="challenge_completed",
                       event_key=f"challenge_completed:{user_id}:{week}:{direction}", occurred_at=now,
                       payload=payload)
    await award(session, user_id, reason="challenge", key=f"pts:challenge:{user_id}:{week}:{direction}", now=now,
                points=challenge.points, immediate=True, program_week=week, payload={"direction": direction})
    return ChallengeResult("ok", week, direction)
