"""Условия уровней из декабрьского каталога без зависимости от базы."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from natrium.services import assignments as asg
from natrium.services.progression_rules import PrevWeek, WeekInput, evaluate_week
from natrium.services.workouts import WorkoutProgress, workout_terms


def setup_assignment(*, choices=None, minimum=3, target=4):
    return SimpleNamespace(
        status="setup", setup_step="frequency",
        level_snapshot={"cadence": "weekly", "target_choices": choices,
                        "target_per_week": target, "min_start_per_week": minimum},
        target_per_week=None if choices else target, personal_per_week=None,
        already_doing=False, planned_weekdays=[],
    )


@pytest.mark.asyncio
async def test_weekly_goal_then_personal_frequency():
    a = setup_assignment(choices=[4, 5])
    session = AsyncMock()
    assert asg.frequency_options(a) == [4, 5]
    await asg.choose_frequency(session, a, 5)
    assert asg.frequency_options(a) == [3, 4, 5]
    await asg.choose_frequency(session, a, 3)
    assert (a.target_per_week, a.personal_per_week, a.setup_step) == (5, 3, "days")
    a.plan_b = False
    a.planned_weekdays = [0, 2, 4]
    assert asg.days_error(a) is None


@pytest.mark.asyncio
async def test_weekly_acceleration_skips_start_frequency():
    a = setup_assignment(choices=[4, 5])
    session = AsyncMock()
    await asg.mark_already_doing(session, a)
    assert asg.frequency_options(a) == [4, 5]
    await asg.choose_frequency(session, a, 5)
    assert a.already_doing and a.target_per_week == a.personal_per_week == 5
    assert a.setup_step == "days"


@pytest.mark.asyncio
async def test_weekly_fixed_goal_has_frequency_ladder():
    a = setup_assignment(minimum=1, target=2)
    assert asg.frequency_options(a) == [1, 2]
    await asg.choose_frequency(AsyncMock(), a, 1)
    assert a.target_per_week == 2 and a.personal_per_week == 1


def test_weekly_lower_frequency_and_raise_keep_checkpoint_target():
    result = evaluate_week(WeekInput(
        per_week=5, target=5, plan_b=False, accelerated=True, already_checkpointed=False,
        done=2, cadence="weekly", min_start=3, target_choices=(4, 5),
    ))
    assert result.offer.options == ("keep", "f:3", "f:4")
    result = evaluate_week(WeekInput(
        per_week=3, target=5, plan_b=False, accelerated=False, already_checkpointed=False,
        done=3, cadence="weekly", min_start=3, target_choices=(4, 5),
        prev=PrevWeek(per_week=3, streak=1),
    ))
    assert result.offer.options == ("f:4", "f:5", "stay")


@pytest.mark.parametrize("personal,plan_b,required", [(3, False, 3), (4, False, 4), (5, True, 3), (5, False, 5)])
def test_combined_training_composition(personal, plan_b, required):
    a = SimpleNamespace(
        direction_code="activity", level_snapshot={
            "composition_version": 2, "plan_b_target_per_week": 3,
        }, personal_per_week=personal, target_per_week=5, plan_b=plan_b,
    )
    target, full = workout_terms(a, None)
    assert (target, full) == (required, True)
    assert WorkoutProgress(strength=8).credited(full=full, per_week=target) == 2
    assert WorkoutProgress(other=8).credited(full=full, per_week=target) == target - 2
    assert WorkoutProgress(strength=2, other=target - 2).credited(full=full, per_week=target) == target
    assert WorkoutProgress(untyped=8).credited(full=full, per_week=target) == 0


def test_schedule_plan_b_keeps_both_times():
    snapshot = {
        "checklist_template": "Отбой в {bedtime} ±30 минут, подъём в окне {wake_window}",
        "rules": {"wake_window_minutes": 60, "bedtime_tolerance_minutes": 30},
        "plan_b_text": "6 из 7",
    }
    text = asg.render_line_text(snapshot, {"bedtime": "23:30", "wake_window_start": "07:00"}, plan_b=True)
    assert "23:30" in text and "7:00–8:00" in text and "6 из 7" in text


async def test_catalog_combined_training_full_setup_and_persisted_credit(world):
    from datetime import date, time, timedelta

    from sqlalchemy import select

    from natrium.models import Assignment, Level
    from natrium.services.checklists import mark_line, week_done_counts
    from natrium.services.schedule import MORNING
    from tests.factories import create_user, msk, slot_of

    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9))
    user_id = await create_user(world, levels={}, start_date=start)
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "activity.combined_training"))
        a = await asg.create_setup_assignment(session, user_id, level)
        assert a.level_snapshot["composition_version"] == 2
        await asg.choose_frequency(session, a, 5)
        await asg.choose_frequency(session, a, 3)
        for day in (0, 1, 2):
            await asg.toggle_day(session, a, day)
        await asg.confirm_days(session, a)
        await asg.answer_prep_step(session, a, done=False, now=world.clock.now())
        await asg.activate_assignment(session, a, now=world.clock.now())
        assignment_id = a.id

    for offset, kind in enumerate(("strength", "strength", "strength", "other")):
        report = start + timedelta(days=offset)
        await world.tick(slot_of(report, MORNING, time(8, 30)))
        checklist = await world.checklist(user_id, report)
        line = next(line for line in await world.lines(checklist.id) if line.assignment_id == assignment_id)
        async with world.session_factory.begin() as session:
            result = await mark_line(
                session, user_id=user_id, line_id=line.id, now=world.clock.now(),
                action="d" if line.required else "e", workout_type=kind,
            )
            assert result.status == "ok"
            counts = await week_done_counts(session, user_id, 1)
            assert counts[assignment_id] == (1, 2, 2, 3)[offset]
    async with world.session_factory() as session:
        a = await session.get(Assignment, assignment_id)
        assert (a.target_per_week, a.personal_per_week) == (5, 3)


def test_raised_weekly_frequency_allows_extra_days():
    from datetime import date

    from natrium.services.checklists import compose_line
    from natrium.services.progression import _apply_terms
    from natrium.services.schedule import MORNING

    a = SimpleNamespace(
        id=1, direction_code="activity", plan_b=False, params={}, planned_weekdays=[0],
        target_per_week=2, personal_per_week=1,
        level_snapshot={"cadence": "weekly", "report_scope": "day",
                        "checklist_template": "Силовая тренировка"},
    )
    _apply_terms(a, {"personal_per_week": 2})
    assert a.planned_weekdays == [0]
    extra = compose_line(a, report_date=date(2026, 12, 1), mode=MORNING, done=1, postponed_here=set())
    assert extra["kind"] == "weekly_offplan"
    assert compose_line(a, report_date=date(2026, 12, 2), mode=MORNING, done=2, postponed_here=set()) is None


def test_setup_hints_include_activity_guidance():
    hints = asg.setup_hints({"cadence": "weekly", "rules": {
        "can_split_min_minutes": 10, "trend_note": "Тренд", "medical_warning": "Ограничения",
    }})
    assert any("10 минут" in hint for hint in hints)
    assert any("другой день" in hint for hint in hints)
    assert "Тренд" in hints and "Ограничения" in hints


@pytest.mark.parametrize("key,frequency,next_key,main_finished", [
    ("nutrition.meal_prep", 1, "nutrition.food_diary", False),
    ("nutrition.food_diary", 6, "nutrition.drinks", True),
])
async def test_main_nutrition_boundary(world, key, frequency, next_key, main_finished):
    from datetime import date

    from tests.factories import assignments_of, create_user, events_of, msk, play_week

    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9))
    user_id = await create_user(
        world, levels={key: {"frequency": frequency, "already_doing": True}}, start_date=start,
    )
    await play_week(world, user_id, start, {"nutrition": frequency})
    pending, = await assignments_of(world, user_id, "setup")
    assert pending.level_snapshot["key"] == next_key
    assert bool(await events_of(world, "direction_main_completed")) is main_finished


async def test_checkpoint_skips_inactive_advanced_levels_to_manual_level(world):
    from datetime import date

    from sqlalchemy import select

    from natrium.models import Level
    from natrium.services.catalog_admin import create_level
    from tests.factories import assignments_of, create_user, msk, play_week

    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9))
    async with world.session_factory.begin() as session:
        await session.execute(
            select(Level).where(Level.direction_code == "nutrition", Level.tier == "advanced")
            .with_for_update()
        )
        advanced = list((await session.scalars(
            select(Level).where(Level.direction_code == "nutrition", Level.tier == "advanced")
        )).all())
        for level in advanced:
            level.is_active = False
        result = await create_level(session, "nutrition", {
            "title": "Новый уровень после контрольной точки",
            "task_text": "Новая практика питания.",
            "checklist_template": "Новая практика питания",
            "why_text": "Поддержать устойчивый выбор.", "plan_b_text": "Короткая практика.",
            "materials_text": "", "prep_step_text": "", "target_per_week": "1",
            "min_start_per_week": "", "plan_b_target_per_week": "", "target_choices": "",
            "difficulty": "1", "cadence": "daily", "report_scope": "day",
        }, "c" * 32)
        custom_key = result.obj.key
        assert result.obj.position == max(level.position for level in advanced) + 1
    user_id = await create_user(
        world, levels={"nutrition.food_diary": {"frequency": 6, "already_doing": True}}, start_date=start,
    )
    await play_week(world, user_id, start, {"nutrition": 6})
    pending, = await assignments_of(world, user_id, "setup")
    assert pending.level_snapshot["key"] == custom_key
    assert pending.level_id == result.obj.id


@pytest.mark.parametrize("archived,next_key", [(False, "activity.walk_45"), (True, "activity.walk_20")])
async def test_checkpoint_uses_live_catalog_positions(world, archived, next_key):
    from datetime import date, time

    from sqlalchemy import select

    from natrium.models import DirectionWeek, Level
    from natrium.services.schedule import MORNING
    from tests.factories import assignments_of, create_user, msk, play_week, slot_of

    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9))
    user_id = await create_user(
        world, levels={"activity.walk_30": {"already_doing": True}}, start_date=start,
    )
    await world.tick(slot_of(start, MORNING, time(8, 30)))
    async with world.session_factory.begin() as session:
        row = await session.scalar(select(DirectionWeek).where(DirectionWeek.user_id == user_id))
        row.level_position = 2  # позиция исторической недели до обновления каталога
        if archived:
            level = await session.scalar(select(Level).where(Level.key == "activity.walk_30"))
            level.position, level.is_active = 100, False
    await play_week(world, user_id, start, {"activity": 6})
    pending, = await assignments_of(world, user_id, "setup")
    assert pending.level_snapshot["key"] == next_key


async def test_combined_training_replaces_both_consolidated_tracks(world):
    from sqlalchemy import select

    from natrium.models import Assignment, Level
    from natrium.services.progression import _supersede_habits
    from tests.factories import create_user

    user_id = await create_user(world, levels={})
    async with world.session_factory.begin() as session:
        habits = []
        for key in ("activity.strength_twice", "activity.additional_training", "activity.walk_75"):
            level = await session.scalar(select(Level).where(Level.key == key))
            habit = Assignment(
                user_id=user_id, direction_code="activity", level_id=level.id,
                level_snapshot=asg.level_snapshot(level), status="closed", setup_step="done",
                target_per_week=level.target_per_week, personal_per_week=level.target_per_week,
                planned_weekdays=[], params={}, starts_program_week=1, ended_week=2,
                close_reason="consolidated", checkpoint_week=1,
            )
            habits.append(habit)
            session.add(habit)
        await session.flush()
        level = await session.scalar(select(Level).where(Level.key == "activity.combined_training"))
        new = await asg.create_setup_assignment(session, user_id, level)
        await _supersede_habits(session, new)
        assert [habit.close_reason for habit in habits] == ["superseded", "superseded", "consolidated"]
