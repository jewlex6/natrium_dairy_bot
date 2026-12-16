from datetime import date, time, timedelta

import pytest
from aiogram.methods import SendPhoto

from natrium.models import ProgramWeek, StreakDay, Survey, SurveyAnswer, UserRewards
from natrium.services.access import grant_access
from natrium.services.schedule import EVENING, MORNING, slot_for
from tests.factories import create_user, db_all, events_of, mark, outbox_of
from tests.test_stage_survey import survey_message

START = date(2026, 12, 1)
TZ = "Europe/Moscow"


async def _complete(world, uid, checklist):
    (line,) = await world.lines(checklist.id)
    result = await mark(world, uid, line.id, "d")
    assert result.status == "ok" and result.points > 0


@pytest.mark.parametrize(("mode", "at"), [(MORNING, time(8, 30)), (EVENING, time(20))])
async def test_stage_waits_for_day_28_after_a_short_access_gap(world, mode, at):
    first_slot = slot_for(START, mode, at, TZ)
    # День 28 попадает за минуту до конца исходного доступа. Планировщик пропускает этот слот.
    world.clock.set(first_slot - timedelta(days=1) + timedelta(minutes=1))
    uid = await create_user(
        world, mode=mode, checklist_time=at, start_date=START, access_days=28,
        levels={"nutrition.vegetables": {}},
    )
    for index in range(1, 28):
        report_date = START + timedelta(days=index - 1)
        await world.tick(slot_for(report_date, mode, at, TZ))
        checklist = await world.checklist(uid, report_date)
        assert checklist.program_day_index == index
        await _complete(world, uid, checklist)

    missed_slot = first_slot + timedelta(days=27)
    await world.tick(missed_slot + timedelta(minutes=1))
    (before,) = await db_all(world, UserRewards)
    assert before.streak == before.settled_day_index == 27 and before.points > 0
    assert [w.program_week for w in await db_all(world, ProgramWeek, order=ProgramWeek.program_week)] == [1, 2, 3]
    assert not await events_of(world, "stage_completed")

    renewed_at = missed_slot + timedelta(minutes=2)
    world.clock.set(renewed_at)
    async with world.session_factory.begin() as session:
        renewal = await grant_access(
            session, user_id=uid, request_key="boundary-renewal-stage", now=renewed_at, days=1,
        )
        assert renewal.period.kind == "renew" and renewal.period.starts_at == renewed_at
    await world.tick()
    assert len(await world.checklists(uid)) == 27
    assert not await db_all(world, Survey)
    assert not await outbox_of(world, "stage_image")

    resumed_date = START + timedelta(days=28)
    resumed_slot = slot_for(resumed_date, mode, at, TZ)
    await world.tick(resumed_slot)
    await world.tick()
    checklists = await world.checklists(uid)
    assert [c.program_day_index for c in checklists] == list(range(1, 29))
    day_28 = checklists[-1]
    assert day_28.report_date == resumed_date and day_28.scheduled_for == resumed_slot
    assert day_28.delivery_attempts == 1
    assert not await db_all(world, Survey)

    # Доступ уже истёк, однако день 28 можно открыть и заполнить до сохранённого дедлайна.
    await world.tick(renewal.period.ends_at)
    await world.press(f"cl:open:{day_28.id}", message_id=day_28.message_id)
    reopened = await world.checklist(uid, resumed_date)
    assert reopened.message_id != day_28.message_id
    await _complete(world, uid, day_28)
    still_open = await world.checklist(uid, resumed_date)
    assert still_open.completed_at is not None and still_open.closed_at is None
    assert still_open.deadline_at == day_28.deadline_at
    assert not await events_of(world, "stage_completed")

    await world.tick(day_28.deadline_at)
    closed = await world.checklist(uid, resumed_date)
    assert closed.closed_at == closed.deadline_at == day_28.deadline_at
    await world.tick(day_28.deadline_at + timedelta(hours=8))
    await world.new_scheduler().tick()
    (week_four,) = await db_all(world, ProgramWeek, ProgramWeek.program_week == 4)
    assert (week_four.days, week_four.completed_days) == (7, 7)
    assert week_four.summary["stage_summary"]["days"] == 28
    assert week_four.summary["stage_summary"]["completed_days"] == 28
    assert len(await events_of(world, "stage_completed")) == 1
    assert len(world.rec.sent(SendPhoto)) == 1
    assert len(await db_all(world, Survey)) == 1
    assert len([msg for msg in world.sends() if "Опрос по итогам этапа 1" in msg.text]) == 1
    message, answers = survey_message(world)
    await world.press(answers["Отлично"], message_id=message.id)
    (answer,) = await db_all(world, SurveyAnswer)
    assert answer.question_key == "mood" and answer.answer == "great"

    (after,) = await db_all(world, UserRewards)
    assert after.points > before.points and after.streak == after.settled_day_index == 28
    assert len(await db_all(world, StreakDay)) == 28
