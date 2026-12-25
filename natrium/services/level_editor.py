"""Редактор уровня в админке: предпросмотр экранов ученика.

Предпросмотр строит экраны теми же функциями, что и Mini App (`habit_screens.build_*`), на объектах `Level` и
`Assignment`, которые не добавляются в сессию: в базу ничего не пишется.
"""

import html
from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot.checklist_view import render_line
from natrium.models import Assignment, ContentItem, Direction, Level
from natrium.services import content_progress, habit_screens, path
from natrium.services.app_texts import load_labels
from natrium.services.assignments import level_snapshot, render_line_text
from natrium.services.checklists import LineSnapshot
from natrium.services.habit_actions import Action
from natrium.services.level_variants import ALTERNATIVE_VARIANT, MAIN_VARIANT, VARIANT_OPTIONS
from natrium.services.workouts import WorkoutProgress, typed_workouts, workout_terms

STATE_MAIN, STATE_PLAN_B, STATE_ALTERNATIVE = "main", "plan_b", "alternative"
# Личные параметры ученика для подстановок {wake_window} и {bedtime}: в каталоге их нет.
SAMPLE_PARAMS = {"wake_window_start": "07:00", "bedtime": "23:00"}


async def open_students(session: AsyncSession, level_ids: list[int]) -> dict[int, int]:
    """Сколько учеников на каждом уровне: проходят, настраивают, ждут начала или отложили."""
    rows = await session.execute(
        select(Assignment.level_id, func.count(Assignment.user_id.distinct()))
        .where(Assignment.level_id.in_(level_ids), Assignment.status != "closed").group_by(Assignment.level_id)
    )
    return {level_id: count for level_id, count in rows}


def draft_level(level: Level, changes: dict[str, Any]) -> Level:
    """Копия уровня с несохранёнными правками. В сессию не добавляется."""
    values = {column.key: deepcopy(getattr(level, column.key)) for column in Level.__table__.columns}
    values.update(deepcopy(changes))
    return Level(**values)


def preview_states(level: Level) -> list[str]:
    states = [STATE_MAIN, STATE_PLAN_B]
    if VARIANT_OPTIONS in level_snapshot(level):
        states.append(STATE_ALTERNATIVE)
    return states


def draft_assignment(level: Level, state: str) -> Assignment:
    snap = level_snapshot(level)
    if options := snap.pop(VARIANT_OPTIONS, None):
        key = ALTERNATIVE_VARIANT if state == STATE_ALTERNATIVE else MAIN_VARIANT
        snap = {**options[key], "variant_key": key}
    return Assignment(
        id=0, direction_code=level.direction_code, level_id=level.id, level_snapshot=snap, status="active",
        params=dict(SAMPLE_PARAMS), plan_b=state == STATE_PLAN_B, accelerated=False, already_doing=False,
    )


async def _direction_path(session: AsyncSession, direction: Direction, level: Level) -> path.DirectionPath:
    """Лестница направления глазами ученика, который сейчас на этом уровне."""
    rows = list((await session.scalars(
        select(Level).where(Level.direction_code == direction.code, Level.is_active.is_(True))
        .order_by(Level.position)
    )).all())
    levels = [row for row in rows if row.id != level.id] + [level]
    levels.sort(key=lambda row: row.position)
    ladder = [
        path.PathLevel(
            row.position, row.title or "Без названия", row.tier,
            "current" if row is level else "done" if row.position < level.position else "locked",
            None, row.difficulty,
        )
        for row in levels
    ]
    return path.DirectionPath(
        direction.code, direction.emoji, direction.title, ladder, level.position, len(ladder),
        description=direction.description,
    )


async def build_preview(session: AsyncSession, level: Level, state: str, *, now: datetime) -> dict[str, Any]:
    """Экраны «О задании», «Мои задания», «Путь» и строка чек-листа для `level` (сохранённого или черновика)."""
    with session.no_autoflush:
        direction = await session.get(Direction, level.direction_code)
        materials = await habit_screens.level_materials(session, level.id) if level.id is not None else []
        direction_path = await _direction_path(session, direction, level)
        t = await load_labels(session)
    states = preview_states(level)
    if state not in states:
        state = STATE_MAIN
    assignment = draft_assignment(level, state)
    snap = assignment.level_snapshot
    basis = path.assignment_basis(assignment)
    difficulty = path.snapshot_difficulty(assignment, {})
    workouts = WorkoutProgress() if basis.typed else None
    workout_text = path.CurrentWeekProgress(assignment, basis, None, 0, workouts).workout_progress(t)

    def material(item: ContentItem):
        return habit_screens.build_material_card(
            item, studied=False, is_new=content_progress.is_new(item, set(), now), level_position=level.position,
            study=lambda: Action(label=t("app.task.study"), action="preview"), t=t,
        )

    task = habit_screens.build_assignment_screen(
        page="tasks", direction=direction, assignment=assignment, basis=basis, level_position=level.position,
        difficulty=difficulty, week_done=0, week_total=basis.per_week,
        prep_action=Action(label=t("app.common.done"), action="preview"), materials=materials, material=material, t=t,
    )
    card = habit_screens.build_task_card(
        direction=direction, assignment=assignment, basis=basis, level_position=level.position,
        difficulty=difficulty, credited=0, workout_text=workout_text, checkpoint_weeks=None, t=t,
    )
    screens = {
        "task": task,
        "tasks": habit_screens.build_tasks_screen(1, [], [card], t),
        "path": habit_screens.build_direction_screen(direction_path, t),
    }
    for screen in screens.values():
        screen.texts = t.client() or None
    return {
        "screens": {name: s.model_dump(mode="json", by_alias=True, exclude_none=True) for name, s in screens.items()},
        "line": _chat_line(direction, assignment, basis, workouts),
        "state": state,
        "states": states,
    }


def _chat_line(
    direction: Direction, assignment: Assignment, basis: path.AssignmentBasis, workouts: WorkoutProgress | None,
) -> str:
    """Строка этого задания в чек-листе, как её напишет бот в начале недели."""
    snap = assignment.level_snapshot
    progress = None
    if workouts is not None and typed_workouts(assignment):
        target, full = workout_terms(assignment, None)
        progress = workouts.describe(target, full=full)
    line = LineSnapshot(
        line_id=0, direction_code=direction.code, emoji=direction.emoji, direction_title=direction.title,
        text=render_line_text(snap, assignment.params, plan_b=assignment.plan_b, per_week=basis.per_week),
        kind=snap["cadence"], required=True, answer=None, week_done=0, week_target=basis.per_week,
        workout_progress=progress, diary_prompt=(snap.get("rules") or {}).get("diary_prompt"),
    )
    return html.unescape(render_line(line))
