import asyncio
from datetime import date, time, timedelta

import pytest
from aiogram.methods import EditMessageText
from sqlalchemy import select

from natrium.models import Assignment, BotOutbox, DirectionWeek, Level, PointsLedger, ProgramWeek, ProgressOffer, UserEvent
from natrium.services import assignments as asg
from natrium.services.checklists import load_snapshot, mark_line, week_done_counts
from natrium.services.progression import answer_offer
from natrium.services.schedule import MORNING
from tests.factories import create_user, msk, slot_of

LEVEL = "activity.three_activities"
START = date(2026, 11, 30)


async def setup(world, *, accelerated=False, plan_b=False, frequency=3, typed=True):
    world.clock.set(msk(2026, 11, 30, 9))
    # Восстанавливаем условия выданной до обновления карточки.
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "activity.combined_training"))
        level.key = LEVEL
        level.title = "3 активности в неделю"
        level.task_text = "3 активности в неделю: 2 силовые + 1 новая или любимая"
        level.checklist_template = "Активность: силовая или новая/любимая"
        level.target_per_week = 3
        level.target_choices = None
        level.min_start_per_week = None
        level.plan_b_text = "2 активности"
        level.plan_b_target_per_week = 2
        level.rules = {"composition": [
            {"kind": "strength", "count": 2, "label": "Силовая"},
            {"kind": "other", "count": 1, "label": "Новая или любимая активность"},
        ]}
    uid = await create_user(world, levels={LEVEL: {"days": [0, 3, 5]}}, start_date=START)
    async with world.session_factory.begin() as session:
        assignment = await session.scalar(select(Assignment).where(Assignment.user_id == uid))
        snap = {k: v for k, v in assignment.level_snapshot.items() if k != "composition_version"}
        if typed:
            snap["composition_version"] = 1
        assignment.level_snapshot = snap
        assignment.accelerated = accelerated
        assignment.plan_b = plan_b
        assignment.personal_per_week = frequency
        aid = assignment.id
    return uid, aid


async def issue(world, uid, day):
    report = START + timedelta(days=day)
    await world.tick(slot_of(report, MORNING, time(8, 30)))
    checklist = await world.checklist(uid, report)
    lines = await world.lines(checklist.id)
    return checklist, lines[0] if lines else None


async def mark(world, uid, line, kind=None, action=None):
    async with world.session_factory.begin() as session:
        return await mark_line(
            session, user_id=uid, line_id=line.id, now=world.clock.now(),
            action=action or ("d" if line.kind == "weekly_planned" else "e"), workout_type=kind,
        )


async def counted(world, uid, aid, week=1):
    async with world.session_factory() as session:
        return (await week_done_counts(session, uid, week)).get(aid, 0)


@pytest.mark.parametrize(
    ("accelerated", "types", "credited", "outcome"),
    [
        (False, ("strength", "strength", "strength"), 2, "fail"),
        (False, ("strength", "other", "strength"), 3, "success"),
        (True, ("other", "other", "other"), 1, "accelerated_failed"),
        (True, ("other", "strength", "strength"), 3, "checkpoint"),
    ],
)
async def test_week_progression_uses_composition(world, accelerated, types, credited, outcome):
    uid, aid = await setup(world, accelerated=accelerated)
    for day in range(7):
        cl, line = await issue(world, uid, day)
        if day < len(types):
            assert (await mark(world, uid, line, types[day])).status == "ok"
        elif day == 3 and credited < 3:
            assert line is not None
            async with world.session_factory() as session:
                view = await load_snapshot(session, cl.id, now=world.clock.now())
                assert f"силовых {2 - min(2, types.count('strength'))}" in view.lines[0].workout_progress
        elif credited == 3:
            assert line is None
    assert await counted(world, uid, aid) == credited
    await issue(world, uid, 7)
    async with world.session_factory() as session:
        terms = await session.scalar(select(DirectionWeek).where(DirectionWeek.user_id == uid, DirectionWeek.program_week == 1))
        assignment = await session.get(Assignment, aid)
        summary = await session.scalar(select(ProgramWeek).where(ProgramWeek.user_id == uid, ProgramWeek.program_week == 1))
        outbox = await session.scalar(select(BotOutbox).where(
            BotOutbox.user_id == uid, BotOutbox.ref_key == f"week_summary:{uid}:1",
        ))
        assert (terms.done, terms.outcome) == (credited, outcome)
        assert assignment.checkpoint_week == (1 if outcome == "checkpoint" else None)
        assert "Состав недели" in summary.summary["directions"][0]["workout_progress"]
        assert "Состав недели" in outbox.body


async def test_missing_type_can_follow_three_identical_and_postpone(world):
    uid, aid = await setup(world)
    for day in range(3):
        _, line = await issue(world, uid, day)
        assert (await mark(world, uid, line, "strength")).status == "ok"
    assert await counted(world, uid, aid) == 2
    planned, line = await issue(world, uid, 3)
    assert line.kind == "weekly_planned"
    assert (await mark(world, uid, line, action="p")).status == "ok"
    [postponed] = await world.lines(planned.id)
    assert (postponed.answer, postponed.workout_type) == ("postponed", None)
    _, carried = await issue(world, uid, 4)
    assert carried.kind == "weekly_planned"
    assert (await mark(world, uid, carried)).status == "denied"
    assert (await mark(world, uid, carried, "other")).status == "ok"
    assert await counted(world, uid, aid) == 3
    _, line = await issue(world, uid, 5)
    assert line is None


async def test_two_complete_weeks_reach_regular_checkpoint(world):
    uid, aid = await setup(world)
    for day in range(14):
        _, line = await issue(world, uid, day)
        offset = day % 7
        if offset < 3:
            assert (await mark(world, uid, line, ("strength", "other", "strength")[offset])).status == "ok"
    await issue(world, uid, 14)
    async with world.session_factory() as session:
        assignment = await session.get(Assignment, aid)
        weeks = (await session.scalars(select(DirectionWeek).where(
            DirectionWeek.assignment_id == aid, DirectionWeek.closed_at.is_not(None),
        ).order_by(DirectionWeek.program_week))).all()
    assert [(row.done, row.outcome) for row in weeks] == [(3, "success"), (3, "checkpoint")]
    assert assignment.checkpoint_week == 2


@pytest.mark.parametrize(("plan_b", "frequency"), [(True, 3), (False, 2)])
async def test_reduced_week_uses_its_own_terms(world, plan_b, frequency):
    uid, aid = await setup(world, plan_b=plan_b, frequency=frequency)
    _, first = await issue(world, uid, 0)
    assert (await mark(world, uid, first, "other")).status == "ok"
    cl, second = await issue(world, uid, 1)
    assert second.kind == "weekly_offplan"
    async with world.session_factory.begin() as session:
        assignment = await session.get(Assignment, aid)
        assignment.plan_b, assignment.personal_per_week = False, 3
    assert (await mark(world, uid, second, "other")).status == "ok"
    assert await counted(world, uid, aid) == 2
    async with world.session_factory() as session:
        view = await load_snapshot(session, cl.id, now=world.clock.now())
    assert view.lines[0].week_target == 2
    assert view.lines[0].workout_progress == "Любое сочетание типов. Осталось тренировок: 0."
    _, row = await issue(world, uid, 2)
    assert row is None


async def test_legacy_week_accepts_untyped_marks(world):
    uid, aid = await setup(world, typed=False)
    for day in range(3):
        cl, line = await issue(world, uid, day)
        assert (await mark(world, uid, line)).status == "ok"
        [saved] = await world.lines(cl.id)
        assert saved.workout_type is None
    assert await counted(world, uid, aid) == 3


async def test_concurrent_final_marks_set_one_type(world):
    uid, aid = await setup(world)
    cl, line = await issue(world, uid, 0)
    results = await asyncio.gather(mark(world, uid, line, "strength"), mark(world, uid, line, "other"))
    assert sorted(result.status for result in results) == ["already", "ok"]
    [saved] = await world.lines(cl.id)
    assert saved.answer == "done" and saved.workout_type == ("strength" if results[0].status == "ok" else "other")
    assert await counted(world, uid, aid) == 1


def buttons(world, message_id):
    edit = [call for call in world.rec.sent(EditMessageText) if call.message_id == message_id][-1]
    return [button.callback_data for row in edit.reply_markup.inline_keyboard for button in row]


async def test_cancel_foreign_and_repeated_confirmation(world):
    uid, aid = await setup(world)
    other = await create_user(world, telegram_id=888, levels={})
    cl, line = await issue(world, uid, 0)
    mid = cl.message_id
    open_choice = f"cl:{line.id}:w"
    await world.press(open_choice, telegram_id=888, message_id=mid)
    assert not world.rec.sent(EditMessageText)
    await world.press(open_choice, message_id=mid)
    strength = next(cb for cb in buttons(world, mid) if cb.endswith(":s"))
    await world.press(strength, message_id=mid)
    confirm, cancel = buttons(world, mid)
    await world.press(confirm, telegram_id=888, message_id=mid)
    assert (await world.lines(cl.id))[0].answer is None
    assert (await mark(world, other, line, "strength")).status == "denied"
    await world.press(cancel, message_id=mid)
    await world.press(confirm, message_id=mid)
    assert (await world.lines(cl.id))[0].answer is None
    async with world.session_factory() as session:
        assert await session.scalar(select(UserEvent).where(UserEvent.line_id == line.id)) is None
        assert await session.scalar(select(PointsLedger).where(PointsLedger.line_id == line.id)) is None
    assert await counted(world, uid, aid) == 0
    await world.press(open_choice, message_id=mid)
    other_choice = next(cb for cb in buttons(world, mid) if cb.endswith(":o"))
    await world.press(other_choice, message_id=mid)
    confirm, _ = buttons(world, mid)
    await asyncio.gather(*(world.press(confirm, message_id=mid) for _ in range(2)))
    [saved] = await world.lines(cl.id)
    assert (saved.answer, saved.workout_type) == ("done", "other")
    async with world.session_factory() as session:
        events = (await session.scalars(select(UserEvent).where(UserEvent.line_id == line.id))).all()
        rewards = (await session.scalars(select(PointsLedger).where(PointsLedger.line_id == line.id))).all()
        assert len(events) == len(rewards) == 1


async def test_returned_habit_keeps_typed_snapshot(world):
    uid, aid = await setup(world)
    async with world.session_factory.begin() as session:
        habit = await session.get(Assignment, aid)
        habit.status, habit.close_reason = "closed", "consolidated"
        offer = ProgressOffer(
            user_id=uid, assignment_id=aid, direction_code="activity", kind="habit_slipping",
            source_week=1, options=["return"], status="open",
        )
        session.add(offer)
        await session.flush()
        result = await answer_offer(session, uid, offer.id, "return", world.clock.now())
        assert result.status == "ok"
    _, row = await issue(world, uid, 0)
    assert row.assignment_id != aid
    assert (await mark(world, uid, row)).status == "denied"
    assert (await mark(world, uid, row, "strength")).status == "ok"
    assert await counted(world, uid, row.assignment_id) == 1


@pytest.mark.parametrize(("target", "types", "credited"), [
    (4, ("strength", "strength", "other", "other"), 4),
    (4, ("strength", "strength", "strength", "other"), 3),
    (5, ("strength", "strength", "other", "other", "other"), 5),
    (5, ("other", "other", "other", "other", "strength"), 4),
])
async def test_final_training_composition(world, target, types, credited):
    world.clock.set(msk(2026, 11, 30, 9))
    uid = await create_user(world, levels={
        "activity.combined_training": {"days": list(range(target)), "already_doing": True},
    }, start_date=START)
    async with world.session_factory() as session:
        assignment = await session.scalar(select(Assignment).where(Assignment.user_id == uid))
        assert assignment.level_snapshot["composition_version"] == 2
        assert assignment.target_per_week == target
    for day, kind in enumerate(types):
        _, line = await issue(world, uid, day)
        assert (await mark(world, uid, line, kind)).status == "ok"
    assert await counted(world, uid, assignment.id) == credited
    for day in range(len(types), 8):
        await issue(world, uid, day)
    async with world.session_factory() as session:
        term = await session.scalar(select(DirectionWeek).where(
            DirectionWeek.assignment_id == assignment.id, DirectionWeek.program_week == 1,
        ))
        assert (term.done, term.outcome) == (credited, "checkpoint" if credited == target else "accelerated_failed")


@pytest.mark.parametrize("plan_b", [False, True])
async def test_final_training_reduced_frequency_keeps_strength_requirement(world, plan_b):
    world.clock.set(msk(2026, 11, 30, 9))
    uid = await create_user(world, levels={}, start_date=START)
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "activity.combined_training"))
        assignment = await asg.create_setup_assignment(session, uid, level)
        await asg.choose_frequency(session, assignment, 4)
        await asg.choose_frequency(session, assignment, 3)
        for day in range(3):
            await asg.toggle_day(session, assignment, day)
        await asg.confirm_days(session, assignment)
        await asg.answer_prep_step(session, assignment, done=False, now=world.clock.now())
        await asg.activate_assignment(session, assignment, now=world.clock.now())
        assignment.plan_b = plan_b
        assert assignment.level_snapshot["composition_version"] == 2
        assert assignment.target_per_week == 4 and assignment.personal_per_week == 3
    for day, kind in enumerate(("other", "other", "strength", "strength")):
        _, line = await issue(world, uid, day)
        assert (await mark(world, uid, line, kind)).status == "ok"
        assert await counted(world, uid, assignment.id) == (1, 1, 2, 3)[day]
    _, line = await issue(world, uid, 4)
    assert line is None
