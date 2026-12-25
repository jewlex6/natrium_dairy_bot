"""Полный путь по каталогу клиента от 20 декабря."""

from datetime import timedelta

from natrium.models import (
    Assignment,
    Checklist,
    ChecklistLine,
    DirectionWeek,
    HabitCheck,
    ProgramWeek,
)
from natrium.services.challenges import challenges_for_week
from natrium.services.demo.history import HistoryPlayer
from tests.demo_helpers import dworld, make_demo_user  # noqa: F401
from tests.factories import db_all, events_of


async def test_december_full_journey(dworld):  # noqa: F811
    world = dworld
    uid = await make_demo_user(world)
    targets = {
        "nutrition": (6, 6, 6, 6, 6, 2, 6, 6, 6),
        "sleep": (6, 6, 5, 6, 5, 6, 5, 7),
        "activity": (6, 1, 6, 6, 2, 2, 6, 6, 4),
    }
    async with world.session_factory() as session:
        player = HistoryPlayer(session, uid, world.settings, now=world.clock.now())
        calendar = player.calendar(19 * 7)
        at = player.slot(calendar.first) - timedelta(days=1)
        await player.onboard(at, start_date=calendar.first)
        await player.grant_covering(at, through=world.clock.now())
        for week in range(1, 20):
            level = (week - 1) // 2
            done = {direction: goals[level] for direction, goals in targets.items() if level < len(goals)}
            workout_types = ("strength", "strength", "other", "other") if level == 8 else ()
            await player.play_week(calendar.first + timedelta(weeks=week - 1), done, workout_types=workout_types)
            if week % 2 == 0:
                for direction, goals in targets.items():
                    if level + 1 < len(goals):
                        card = await player.setup_card(direction)
                        await player.complete_card(player.last_close_at + timedelta(minutes=1), card.id,
                                                   frequency=goals[level + 1])
        await session.commit()

    rows = await db_all(world, DirectionWeek, DirectionWeek.user_id == uid)
    for direction, goals in targets.items():
        checkpoints = sorted((r.program_week, r.level_position) for r in rows
                             if r.direction_code == direction and r.outcome == "checkpoint")
        assert checkpoints == [(2 * i, i) for i in range(1, len(goals) + 1)]
    assert len(await events_of(world, "checkpoint_reached")) == 26
    main = await events_of(world, "direction_main_completed")
    assert len(main) == 3
    assert sorted(e.payload["week"] for e in main) == [12, 12, 14]
    assert len(await events_of(world, "direction_completed")) == 3
    assert len(await events_of(world, "program_completed")) == 1

    weeks = await db_all(world, ProgramWeek, ProgramWeek.user_id == uid, order=ProgramWeek.program_week)
    assert [w.program_week for w in weeks if w.summary.get("stage_summary")] == [4, 8, 12, 16, 18]
    # два места уровня идут по очереди: уровень здесь длится две недели
    async with world.session_factory() as s:
        nutrition = [(await challenges_for_week(s, uid, week))[0].text for week in (1, 2, 3, 4, 10, 18, 19)]
    assert nutrition == [
        "Спланировать и купить овощи на неделю",
        "Есть овощи разных цветов и бобовые хотя бы 2 раза за неделю",
        "Спланировать и купить белок на неделю", "1 порция молочных продуктов в день", None,
        "Написать себе, что изменилось с начала программы", None,
    ]

    final = [r for r in rows if r.level_key == "activity.combined_training"]
    assert [(r.program_week, r.done, r.per_week) for r in sorted(final, key=lambda r: r.program_week)] == [
        (17, 4, 4), (18, 4, 4),
    ]
    workouts = await db_all(world, ChecklistLine, ChecklistLine.assignment_id == final[0].assignment_id,
                            ChecklistLine.answer == "done", order=ChecklistLine.id)
    assert [line.workout_type for line in workouts] == ["strength", "strength", "other", "other"] * 2
    assert not await db_all(world, Assignment, Assignment.user_id == uid, Assignment.status == "active")
    maintenance = await db_all(world, Checklist, Checklist.user_id == uid, Checklist.program_week == 19)
    assert len(maintenance) == 7
    assert not await db_all(world, ChecklistLine, ChecklistLine.checklist_id.in_([c.id for c in maintenance]))
    habits = await db_all(world, HabitCheck, HabitCheck.user_id == uid, HabitCheck.program_week == 19)
    assignments = {a.id: a for a in await db_all(world, Assignment, Assignment.user_id == uid)}
    assert habits
    assert all(assignments[h.assignment_id].close_reason == "consolidated" for h in habits)
    tracks = [(assignments[h.assignment_id].direction_code, assignments[h.assignment_id].level_snapshot["rules"]["track"])
              for h in habits]
    assert len(tracks) == len(set(tracks))
    assert {assignments[h.assignment_id].level_snapshot["key"] for h in habits} == {
        "nutrition.fats", "nutrition.plate", "nutrition.water", "nutrition.meal_prep",
        "nutrition.food_diary", "nutrition.drinks", "nutrition.daily_portions",
        "sleep.no_screens_30", "sleep.morning_daylight", "sleep.duration_8h", "sleep.consistent_schedule",
        "activity.walk_75", "activity.combined_training",
    }
