"""Типы отметок и зачёт тренировок в программной неделе."""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, Checklist, ChecklistLine, DirectionWeek
from natrium.services.assignments import week_target

WORKOUT_LABELS = {"strength": "Силовая", "other": "Новая или любимая активность"}
STRENGTH_TARGET = 2
OTHER_TARGET = 1
FULL_TARGET = STRENGTH_TARGET + OTHER_TARGET


def typed_workouts(assignment: Assignment) -> bool:
    snap = assignment.level_snapshot
    return (
        assignment.direction_code == "activity" and snap.get("composition_version") in (1, 2)
    )


@dataclass(frozen=True)
class WorkoutProgress:
    strength: int = 0
    other: int = 0
    untyped: int = 0

    def credited(self, *, full: bool, per_week: int = FULL_TARGET) -> int:
        if full:
            return min(self.strength, STRENGTH_TARGET) + min(self.other, per_week - STRENGTH_TARGET)
        return self.strength + self.other + self.untyped

    def describe(self, per_week: int, *, full: bool) -> str:
        if full:
            strength = min(self.strength, STRENGTH_TARGET)
            other_target = per_week - STRENGTH_TARGET
            other = min(self.other, other_target)
            return (
                f"Состав недели: силовые {strength} из {STRENGTH_TARGET}, другие {other} из {other_target}. "
                f"Осталось: силовых {STRENGTH_TARGET - strength}, других {other_target - other}."
            )
        return f"Любое сочетание типов. Осталось тренировок: {max(0, per_week - self.credited(full=False))}."


def workout_terms(assignment: Assignment, terms: DirectionWeek | None) -> tuple[int, bool]:
    """Цель и обязательность состава по условиям именно этой недели."""
    target, plan_b = (terms.per_week, terms.plan_b) if terms else (week_target(assignment), assignment.plan_b)
    version = assignment.level_snapshot.get("composition_version")
    full = version == 2 or (version == 1 and target == FULL_TARGET and not plan_b)
    return target, typed_workouts(assignment) and full


async def direction_weeks(session: AsyncSession, user_id: int, week: int) -> dict[int, DirectionWeek]:
    return {
        row.assignment_id: row for row in (await session.scalars(
            select(DirectionWeek)
            .where(DirectionWeek.user_id == user_id, DirectionWeek.program_week == week)
            .execution_options(populate_existing=True)
        )).all()
    }


async def workout_counts(session: AsyncSession, user_id: int, week: int) -> dict[int, WorkoutProgress]:
    """Фактические отметки по назначению и типу, включая исторические NULL."""
    stmt = (
        select(
            ChecklistLine.assignment_id,
            func.count().filter(ChecklistLine.workout_type == "strength"),
            func.count().filter(ChecklistLine.workout_type == "other"),
            func.count().filter(ChecklistLine.workout_type.is_(None)),
        )
        .join(Checklist, Checklist.id == ChecklistLine.checklist_id)
        .where(Checklist.user_id == user_id, Checklist.program_week == week, ChecklistLine.answer == "done")
        .group_by(ChecklistLine.assignment_id)
    )
    return {aid: WorkoutProgress(strength, other, untyped)
            for aid, strength, other, untyped in (await session.execute(stmt)).all()}
