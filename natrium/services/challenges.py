"""Personal weekly challenges. Selection is persisted independently of completion."""
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import (
    Assignment,
    ChallengeCompletion,
    ChallengeSelection,
    DirectionWeek,
    MiniChallenge,
    ProgramWeek,
    UserProfile,
)
from natrium.seed.catalog_data import MINI_CHALLENGES, NUTRITION_CHALLENGES
from natrium.services.events import record_event
from natrium.services.rewards import award

QUEUE = (8, 10, 12, 14, 15, 16, 17, 18)
RESERVE = tuple(range(19, 27))
CATALOG_POSITIONS = {item["key"]: item["position"] for item in MINI_CHALLENGES}


def choose_position(level_key: str | None, first_week: bool, accelerated: bool, history: list[int]) -> int:
    phases = tuple(CATALOG_POSITIONS[key] for key in NUTRITION_CHALLENGES.get(level_key, ()))
    if len(phases) == 2:
        return phases[0] if first_week and not accelerated else phases[1]
    if phases and first_week:
        return phases[0]
    used = set(history)
    for position in QUEUE:
        if position not in used:
            return position
    reserve_count = sum(position in RESERVE for position in history)
    return RESERVE[reserve_count % len(RESERVE)]


@dataclass(frozen=True)
class ChallengeInfo:
    week: int
    position: int
    text: str
    completed: bool


async def challenge_for_week(session: AsyncSession, user_id: int, week: int) -> ChallengeInfo | None:
    if week < 1:
        return None
    selected = await session.get(ChallengeSelection, (user_id, week), populate_existing=True)
    if selected is None:
        # Serialize initial selection with progression and concurrent completion.
        profile = await session.scalar(select(UserProfile).where(UserProfile.user_id == user_id).with_for_update())
        if profile is None:
            return None
        selected = await session.get(ChallengeSelection, (user_id, week), populate_existing=True)
    completion = await session.scalar(select(ChallengeCompletion).where(
        ChallengeCompletion.user_id == user_id, ChallengeCompletion.program_week == week))
    if selected is None:
        assignment = await session.scalar(
            select(Assignment).join(DirectionWeek, DirectionWeek.assignment_id == Assignment.id).where(
                DirectionWeek.user_id == user_id, DirectionWeek.program_week == week,
                DirectionWeek.direction_code == "nutrition"))
        if assignment is None:
            assignment = await session.scalar(select(Assignment).where(
                Assignment.user_id == user_id, Assignment.direction_code == "nutrition",
                Assignment.status.in_(("active", "scheduled")),
                Assignment.starts_program_week <= week,
                (Assignment.closes_at_week.is_(None) | (Assignment.closes_at_week > week)),
            ).order_by(Assignment.starts_program_week.desc(), Assignment.id.desc()).limit(1))
        position = completion.challenge_position if completion else await _position(session, user_id, week, assignment)
        item = await session.scalar(select(MiniChallenge).where(MiniChallenge.position == position))
        if item is None:
            return None
        selected = ChallengeSelection(user_id=user_id, program_week=week,
                                      challenge_position=position, text=item.text)
        session.add(selected)
        await session.flush()
    return ChallengeInfo(week, selected.challenge_position, selected.text, completion is not None)


async def _position(session: AsyncSession, user_id: int, week: int, assignment: Assignment | None) -> int:
    history = list((await session.scalars(select(ChallengeSelection.challenge_position).where(
        ChallengeSelection.user_id == user_id, ChallengeSelection.program_week < week,
        ChallengeSelection.legacy.is_(False)
    ).order_by(ChallengeSelection.program_week))).all())
    return choose_position(
        assignment.level_snapshot.get("key") if assignment else None,
        bool(assignment and assignment.starts_program_week == week),
        bool(assignment and (assignment.already_doing or assignment.accelerated)), history)


async def reselect_challenge(
    session: AsyncSession, user_id: int, week: int, assignment: Assignment | None,
) -> bool:
    """Recalculate an unfinished selection after a live nutrition assignment change.

    The caller holds the profile lock and has compared the old and new assignment IDs.
    """
    selected = await session.get(ChallengeSelection, (user_id, week), populate_existing=True)
    if selected is None or selected.legacy:
        return False
    completed = await session.scalar(select(ChallengeCompletion.id).where(
        ChallengeCompletion.user_id == user_id, ChallengeCompletion.program_week == week))
    if completed is not None:
        return False
    position = await _position(session, user_id, week, assignment)
    if selected.challenge_position == position:
        return False
    item = await session.scalar(select(MiniChallenge).where(MiniChallenge.position == position))
    if item is None:
        return False
    selected.challenge_position, selected.text = position, item.text
    await session.flush()
    return True


async def current_challenge(session: AsyncSession, user_id: int) -> ChallengeInfo | None:
    from natrium.services.progression import latest_week
    week = await latest_week(session, user_id)
    return await challenge_for_week(session, user_id, week) if week else None


@dataclass(frozen=True)
class ChallengeResult:
    status: str
    week: int
    position: int | None = None


async def complete_challenge(session: AsyncSession, user_id: int, week: int, now: datetime) -> ChallengeResult:
    from natrium.services.progression import latest_week, lock_profile
    await lock_profile(session, user_id)
    current = await latest_week(session, user_id)
    if week < 1 or week not in (current, current - 1):
        return ChallengeResult("unavailable", week)
    challenge = await challenge_for_week(session, user_id, week)
    if challenge is None:
        return ChallengeResult("unavailable", week)
    new_id = await session.scalar(insert(ChallengeCompletion).values(
        user_id=user_id, program_week=week, challenge_position=challenge.position, completed_at=now
    ).on_conflict_do_nothing(index_elements=[ChallengeCompletion.user_id, ChallengeCompletion.program_week])
      .returning(ChallengeCompletion.id))
    if new_id is None:
        return ChallengeResult("already", week, challenge.position)
    await record_event(session, user_id=user_id, kind="challenge_completed",
                       event_key=f"challenge_completed:{user_id}:{week}", occurred_at=now,
                       payload={"week": week, "position": challenge.position})
    await award(session, user_id, reason="challenge", key=f"pts:challenge:{user_id}:{week}", now=now,
                immediate=True, program_week=week, payload={"position": challenge.position})
    summary = await session.scalar(select(ProgramWeek).where(ProgramWeek.user_id == user_id, ProgramWeek.program_week == week))
    if summary and (data := summary.summary.get("challenge")) and data.get("week") == week:
        summary.summary = {**summary.summary, "challenge": {**data, "completed": True}}
    return ChallengeResult("ok", week, challenge.position)
