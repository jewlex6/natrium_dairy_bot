"""Данные итога недели и итога этапа (хранятся в program_weeks.summary, потребитель — сообщение и этап 04).

Функции выводят данные из direction_weeks, назначений, чек-листов и челленджей уровней. Структура словаря — публичный контракт для этапа 04 (картинка итогов этапа, очки, серия).
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import (
    Assignment,
    Checklist,
    Direction,
    DirectionWeek,
    HabitCheck,
    ProgramWeek,
    ProgressOffer,
    UserProfile,
)
from natrium.services.progression_rules import stage_of, stage_title, stage_bounds, STAGE_END_WEEKS, week_goal
from natrium.services.challenges import challenges_for_week
from natrium.services.workouts import WorkoutProgress, typed_workouts, workout_counts, workout_terms

async def week_totals(session: AsyncSession, user_id: int, week: int) -> tuple[int, int, int, Any, Any]:
    """(дни, заполненные дни, выпавшие из-за сбоя, первая дата, последняя дата) недели по выданным чек-листам."""
    row = (await session.execute(
        select(
            func.count(), func.count().filter(Checklist.completed_at.is_not(None)),
            func.count().filter(Checklist.excused_reason.is_not(None)),
            func.min(Checklist.report_date), func.max(Checklist.report_date),
        ).where(Checklist.user_id == user_id, Checklist.program_week == week)
    )).one()
    return int(row[0]), int(row[1]), int(row[2]), row[3], row[4]


async def _change(
    session: AsyncSession, user_id: int, dw: DirectionWeek, a: Assignment, offers: set[tuple[int, str]]
) -> dict[str, Any] | None:
    if dw.outcome == "checkpoint":
        nxt = await session.scalar(
            select(Assignment).where(
                Assignment.user_id == user_id, Assignment.direction_code == dw.direction_code,
                Assignment.status.in_(("setup", "scheduled")),
            ).order_by(Assignment.id.desc()).limit(1)
        )
        if a.return_of_assignment_id is not None:
            return {"type": "reconsolidated", "title": a.level_snapshot["title"]}
        if nxt is not None:
            return {"type": "new_level", "title": nxt.level_snapshot["title"], "assignment_id": nxt.id,
                    "next_targets": ([nxt.target_per_week] if nxt.target_per_week else
                                     nxt.level_snapshot.get("target_choices") or [nxt.level_snapshot["target_per_week"]]),
                    "next_cadence": nxt.level_snapshot["cadence"]}
        if a.closes_at_week is not None:
            return {"type": "maintenance", "closes_at_week": a.closes_at_week}
        return None
    if dw.outcome in ("raise_frequency", "low_performance", "accelerated_failed"):
        return {"type": dw.outcome}
    if (a.id, "plan_b_return") in offers:
        return {"type": "plan_b_return"}
    if dw.outcome in ("holding", "excused"):
        nxt = await session.scalar(
            select(Assignment).where(
                Assignment.user_id == user_id, Assignment.direction_code == dw.direction_code,
                Assignment.status == "setup",
            ).limit(1)
        )
        if nxt is not None:
            return {"type": "setup_pending", "title": nxt.level_snapshot["title"], "assignment_id": nxt.id}
    return None


async def build_week_summary_data(session: AsyncSession, user_id: int, week: int) -> dict[str, Any]:
    """Данные итога закрытой недели: направления, дни, привычки к проверке, мини-челленджи закрываемой недели."""
    days, completed, excused, first, last = await week_totals(session, user_id, week)
    rows = (await session.execute(
        select(DirectionWeek, Direction, Assignment)
        .join(Direction, Direction.code == DirectionWeek.direction_code)
        .join(Assignment, Assignment.id == DirectionWeek.assignment_id)
        .where(DirectionWeek.user_id == user_id, DirectionWeek.program_week == week)
        .order_by(Direction.position)
        .execution_options(populate_existing=True)
    )).all()
    prev = {  # сравнение с прошлой неделей — только для того же назначения
        (code, aid): done for code, aid, done in (await session.execute(
            select(DirectionWeek.direction_code, DirectionWeek.assignment_id, DirectionWeek.done)
            .where(DirectionWeek.user_id == user_id, DirectionWeek.program_week == week - 1)
        )).all()
    }
    offers = {
        (aid, kind) for aid, kind in (await session.execute(
            select(ProgressOffer.assignment_id, ProgressOffer.kind)
            .where(ProgressOffer.user_id == user_id, ProgressOffer.source_week == week)
        )).all()
    }
    directions = []
    workouts = await workout_counts(session, user_id, week) if any(typed_workouts(a) for _, _, a in rows) else {}
    for dw, direction, a in rows:
        data = {
            "code": dw.direction_code, "emoji": direction.emoji, "title": direction.title,
            "assignment_id": a.id, "level_key": dw.level_key, "level_position": dw.level_position,
            "level_title": a.level_snapshot["title"], "done": dw.done or 0, "per_week": dw.per_week,
            "target": dw.target, "success": None if dw.outcome == "excused" else bool(dw.success),
            "goal": dw.per_week if dw.outcome == "excused" else week_goal(dw.per_week, days - excused), "prev_done": prev.get((dw.direction_code, dw.assignment_id)),
            "outcome": dw.outcome, "plan_b": dw.plan_b, "accelerated": dw.accelerated, "is_return": dw.is_return,
            "change": await _change(session, user_id, dw, a, offers),
        }
        if typed_workouts(a):
            target, full = workout_terms(a, dw)
            data["workout_progress"] = workouts.get(a.id, WorkoutProgress()).describe(target, full=full)
        directions.append(data)
    habits = [
        {"check_id": c.id, "assignment_id": c.assignment_id, "title": t}
        for c, t in (await session.execute(
            select(HabitCheck, Assignment.level_snapshot["title"].astext)
            .join(Assignment, Assignment.id == HabitCheck.assignment_id)
            .where(HabitCheck.user_id == user_id, HabitCheck.program_week == week)
            .order_by(HabitCheck.id)
        )).all()
    ]
    pending = [
        {"assignment_id": a.id, "direction": a.direction_code, "title": a.level_snapshot["title"]}
        for a in (await session.scalars(
            select(Assignment).where(Assignment.user_id == user_id, Assignment.status == "setup")
            .order_by(Assignment.id)
        )).all()
    ]
    data: dict[str, Any] = {
        "week": week, "stage": stage_of(week), "days": days, "completed_days": completed, "excused_days": excused,
        "first_report_date": first.isoformat() if first else None,
        "last_report_date": last.isoformat() if last else None,
        "directions": directions, "habit_checks": habits, "pending_setup": pending,
        "challenges": [
            {"week": week, "direction": c.direction, "text": c.text, "points": c.points, "completed": c.completed}
            for c in await challenges_for_week(session, user_id, week) if c.text
        ],
    }
    if week in STAGE_END_WEEKS:
        stage_data = await build_stage_summary_data(session, user_id, stage_of(week))
        duration = stage_data["last_week"] - stage_data["first_week"] + 1
        if len(stage_data["weeks"]) == duration and stage_data["days"] == duration * 7:
            data["stage_summary"] = stage_data
    return data


async def build_stage_summary_data(session: AsyncSession, user_id: int, stage: int) -> dict[str, Any]:
    """Итог этапа (4 или 2 программные недели): дни, выполнения по направлениям, чек-поинты, уровни, цели человека."""
    first_week, last_week = stage_bounds(stage)
    weeks = list((await session.scalars(
        select(ProgramWeek.program_week)
        .where(ProgramWeek.user_id == user_id, ProgramWeek.program_week.between(first_week, last_week))
        .order_by(ProgramWeek.program_week)
    )).all())
    totals = (await session.execute(
        select(func.coalesce(func.sum(ProgramWeek.days), 0), func.coalesce(func.sum(ProgramWeek.completed_days), 0),
               func.coalesce(func.sum(ProgramWeek.excused_days), 0))
        .where(ProgramWeek.user_id == user_id, ProgramWeek.program_week.between(first_week, last_week))
    )).one()
    directions = []
    for direction in (await session.scalars(select(Direction).order_by(Direction.position))).all():
        done = await session.scalar(
            select(func.coalesce(func.sum(DirectionWeek.done), 0)).where(
                DirectionWeek.user_id == user_id, DirectionWeek.direction_code == direction.code,
                DirectionWeek.program_week.between(first_week, last_week),
            )
        )
        last = (await session.execute(
            select(DirectionWeek.level_position, DirectionWeek.assignment_id)
            .where(DirectionWeek.user_id == user_id, DirectionWeek.direction_code == direction.code,
                   DirectionWeek.program_week <= last_week)
            .order_by(DirectionWeek.program_week.desc()).limit(1)
        )).first()
        directions.append({
            "code": direction.code, "emoji": direction.emoji, "title": direction.title, "done": int(done or 0),
            "level_position": last.level_position if last else None,
        })
    checkpoints = [
        {"direction": a.direction_code, "title": a.level_snapshot["title"], "week": a.checkpoint_week}
        for a in (await session.scalars(
            select(Assignment)
            .where(Assignment.user_id == user_id, Assignment.checkpoint_week.between(first_week, last_week))
            .order_by(Assignment.checkpoint_week, Assignment.id)
        )).all()
    ]
    profile = await session.get(UserProfile, user_id)
    goals = [g for g in ((profile.goal_short, profile.goal_long) if profile else ()) if g]
    return {
        "stage": stage, "name": stage_title(stage), "first_week": first_week, "last_week": last_week,
        "weeks": weeks, "days": int(totals[0]), "completed_days": int(totals[1]), "excused_days": int(totals[2]),
        "directions": directions, "checkpoints": checkpoints, "goals": goals,
    }
