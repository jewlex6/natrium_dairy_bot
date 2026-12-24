"""Путь по направлениям (этап 04, фаза B): уровни каталога, пройденные / текущий / следующие.

Пройденные и текущий берутся из назначений пользователя (снимок уровня), будущие — из каталога.
Копии-возвраты (`return_of_assignment_id`) путь не меняют. Сервис только читает.
"""

import html
from dataclasses import dataclass, field

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, Direction, DirectionWeek, Level, UserEvent
from natrium.services.assignments import render_line_text
from natrium.services.checklists import week_done_counts
from natrium.services.workouts import WorkoutProgress, direction_weeks, typed_workouts, workout_counts, workout_terms

TRANSITION_EXPLANATION = (
    "Обычный переход: 2 успешные недели подряд на полной цели. При ускорении достаточно одной "
    "успешной недели на полной цели. Неуспешная неделя снимает ускорение.",
    "При сниженной частоте 2 успешные недели подряд дают предложение повысить её. "
    "На Плане Б каждые 2 успешные недели подряд дают выбор: вернуться к основному заданию или остаться.",
)


@dataclass(frozen=True)
class AssignmentBasis:
    title: str
    task: str
    report_text: str
    variant_key: str | None
    report_scope: str | None
    target: int
    per_week: int
    plan_b: bool
    accelerated: bool
    typed: bool
    requires_composition: bool
    plan_b_task: str | None

    @property
    def report_scope_text(self) -> str:
        return {"day": "Отметка за отчётный день.", "night": "Отметка за ночь по выбранному режиму."}.get(
            self.report_scope, ""
        )

    @property
    def composition_text(self) -> str:
        if self.requires_composition:
            other = self.per_week - 2
            return f"Состав недели: 2 силовые + {other} " + ("другая тренировка." if other == 1 else "другие тренировки.")
        if self.typed:
            return "Типы отметок: силовая и другая активность. В зачёт идёт общее число."
        return ""


def assignment_basis(a: Assignment, week: DirectionWeek | None = None) -> AssignmentBasis:
    """Текст из снимка задания, условия из зафиксированной недели, если она уже выдана."""
    snap = a.level_snapshot
    plan_b = week.plan_b if week is not None else a.plan_b
    per_week, requires_composition = workout_terms(a, week)
    accelerated = a.accelerated
    if week is not None:
        accelerated = week.accelerated and (week.done is not None or accelerated)
    return AssignmentBasis(
        title=snap.get("title", snap.get("key", "")),
        task=snap.get("task_text") or "",
        report_text=html.unescape(render_line_text(snap, a.params, plan_b=plan_b, per_week=per_week))
        if snap.get("checklist_template") and (week is None or week.done is None) else "",
        variant_key=snap.get("variant_key"),
        report_scope=snap.get("report_scope"),
        target=week.target if week is not None else a.target_per_week or snap["target_per_week"],
        per_week=per_week,
        plan_b=plan_b,
        accelerated=accelerated,
        typed=typed_workouts(a),
        requires_composition=requires_composition,
        plan_b_task=snap.get("plan_b_text") if plan_b else None,
    )


@dataclass(frozen=True)
class CurrentWeekProgress:
    assignment: Assignment
    basis: AssignmentBasis
    week: DirectionWeek | None
    credited: int
    workouts: WorkoutProgress | None

    @property
    def workout_progress_text(self) -> str:
        if self.workouts is None:
            return ""
        return f"Отметки «Сделано»: силовые — {self.workouts.strength}, другие — {self.workouts.other}."


async def current_week_progress(
    session: AsyncSession, user_id: int, program_week: int, assignments: list[Assignment] | None = None,
) -> list[CurrentWeekProgress]:
    by_assignment = await direction_weeks(session, user_id, program_week)
    weeks = {week.direction_code: week for week in by_assignment.values()}
    if assignments is None:
        assignments = list((await session.scalars(
            select(Assignment).join(Direction, Direction.code == Assignment.direction_code)
            .where(Assignment.user_id == user_id, or_(Assignment.status == "active", Assignment.id.in_(by_assignment)))
            .order_by(Direction.position).execution_options(populate_existing=True)
        )).all())
    counts = await week_done_counts(session, user_id, program_week)
    result = []
    typed_counts = await workout_counts(session, user_id, program_week) if any(
        typed_workouts(a) and (a.status == "active" or a.id in by_assignment) for a in assignments
    ) else {}
    for a in assignments:
        week = weeks.get(a.direction_code)
        if week is None and a.status != "active":
            continue
        if week is not None and week.assignment_id != a.id:
            continue
        credited = week.done if week is not None and week.done is not None else counts.get(a.id, 0)
        basis = assignment_basis(a, week)
        workouts = typed_counts.get(a.id, WorkoutProgress()) if basis.typed and (week is None or week.done is None) else None
        result.append(CurrentWeekProgress(a, basis, week, credited, workouts))
    return result


@dataclass(frozen=True)
class PathLevel:
    position: int
    title: str
    tier: str  # main | advanced
    state: str  # done | current | pending (ждёт настройки) | scheduled (начнётся со следующей недели) | locked
    assignment_id: int | None = None
    difficulty: int = 1


@dataclass(frozen=True)
class DirectionPath:
    code: str
    emoji: str
    title: str
    levels: list[PathLevel] = field(default_factory=list)
    current_position: int = 1  # номер уровня «сейчас» (в поддержании — последний)
    total: int = 0
    maintenance: bool = False
    current_assignment_id: int | None = None  # активное назначение текущего уровня (если есть)
    description: str | None = None

    @property
    def current_index(self) -> int:
        """Порядковый номер на шкале без пропусков каталожной нумерации."""
        if self.maintenance:
            return self.total
        return next((index for index, level in enumerate(self.levels, 1)
                     if level.position == self.current_position), min(self.total, self.done_count + 1))

    @property
    def done_count(self) -> int:
        return sum(1 for level in self.levels if level.state == "done")


@dataclass(frozen=True)
class LevelInfo:
    position: int
    difficulty: int


async def level_infos(session: AsyncSession) -> dict[int, LevelInfo]:
    """Номер и сложность уровней каталога: для назначений, у которых снимок без сложности."""
    rows = (await session.execute(select(Level.id, Level.position, Level.difficulty))).all()
    return {level_id: LevelInfo(position, difficulty) for level_id, position, difficulty in rows}


def snapshot_difficulty(a: Assignment, infos: dict[int, LevelInfo]) -> int:
    """Сложность из снимка назначения; в старых снимках её нет, тогда берём из каталога."""
    value = a.level_snapshot.get("difficulty")
    if isinstance(value, int) and 1 <= value <= 5:
        return value
    info = infos.get(a.level_id)
    return info.difficulty if info else 1


def level_bar(position: int, total: int) -> str:
    """«▰▰▰▱▱▱▱▱»: закрашено position из total."""
    filled = max(0, min(position, total))
    return "▰" * filled + "▱" * (total - filled)


async def direction_paths(session: AsyncSession, user_id: int) -> list[DirectionPath]:
    directions = list((await session.scalars(select(Direction).order_by(Direction.position))).all())
    mine: dict[tuple[str, int], list[Assignment]] = {}
    for a in (await session.scalars(
        select(Assignment).where(Assignment.user_id == user_id, Assignment.return_of_assignment_id.is_(None))
        .order_by(Assignment.id)
    )).all():
        mine.setdefault((a.direction_code, a.level_id), []).append(a)
    catalog: dict[str, list[Level]] = {}
    for level in (await session.scalars(
        select(Level)
        .where(or_(Level.is_active.is_(True), Level.id.in_([level_id for _, level_id in mine])))
        .order_by(Level.direction_code, Level.position).execution_options(populate_existing=True)
    )).all():
        catalog.setdefault(level.direction_code, []).append(level)
    completed = set((await session.scalars(
        select(UserEvent.event_key).where(UserEvent.user_id == user_id, UserEvent.kind == "direction_completed")
    )).all())

    result: list[DirectionPath] = []
    for d in directions:
        levels = catalog.get(d.code, [])
        maintenance = f"direction_completed:{user_id}:{d.code}" in completed
        path_levels: list[PathLevel] = []
        current_assignment: int | None = None
        for level in levels:
            asgs = mine.get((d.code, level.id), [])
            live = next((a for a in asgs if a.status in ("active", "deferred")), None)
            shown = live or (asgs[-1] if asgs else None)
            title = shown.level_snapshot.get("title", level.title) if shown else level.title
            if maintenance or any(a.status == "closed" for a in asgs) or (
                live is not None and live.status == "active" and live.checkpoint_week is not None
            ):
                state, aid = "done", (asgs[-1].id if asgs else None)
            elif live is not None:
                state, aid = "current", live.id
                if live.status == "active":
                    current_assignment = live.id
            elif any(a.status in ("setup", "scheduled") for a in asgs):
                waiting = next(a for a in asgs if a.status in ("setup", "scheduled"))
                state, aid = ("pending" if waiting.status == "setup" else "scheduled"), waiting.id
            else:
                state, aid = "locked", None
            difficulty = (
                shown.level_snapshot.get("difficulty") if shown and isinstance(shown.level_snapshot.get("difficulty"), int)
                else level.difficulty
            )
            path_levels.append(PathLevel(level.position, title, level.tier, state, aid, difficulty))
        if current_assignment is None:
            current_assignment = next((
                a.id for (code, _), assignments in mine.items() if code == d.code
                for a in assignments if a.status == "active"
            ), None)
        total = len(path_levels)
        if maintenance:
            position = path_levels[-1].position if path_levels else 1
        else:
            position = next(
                (p.position for p in path_levels if p.state in ("current", "pending", "scheduled")),
                next((p.position for p in path_levels if p.state == "locked"),
                     path_levels[-1].position if path_levels else 1),
            )
        result.append(DirectionPath(d.code, d.emoji, d.title, path_levels, max(position, 1), total, maintenance,
                                    current_assignment, d.description))
    return result
