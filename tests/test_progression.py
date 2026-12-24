"""Прогрессия (этап 03): закрытие недель, чек-поинты, предложения, План Б, возврат привычки.

Время управляется FixedClock через world.tick; отметки — сервисной функцией mark_line (через factories.mark).
Недели играются helper-ом play_week: 7 чек-листов в слоты утреннего режима 8:30, первая отчётная дата — START.
"""

import asyncio
from datetime import date, time, timedelta

from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import SendMessage
from sqlalchemy import select

from natrium.models import (
    Assignment,
    BotOutbox,
    DirectionWeek,
    HabitCheck,
    ProgramWeek,
    ProgressOffer,
    UserProfile,
)
from natrium.services import progression as prog
from natrium.services.schedule import EVENING, MORNING
from tests.factories import (
    assert_single_active,
    assignments_of,
    callbacks_of,
    complete_card,
    create_user,
    db_all,
    events_of,
    mark,
    msk,
    flow_outbox,
    outbox_of,
    play_week,
    slot_of,
)
from tests.telegram import forbidden, retry_after

START = date(2026, 11, 30)  # понедельник; первая отчётная дата


def week_start(week: int) -> date:
    return START + timedelta(days=7 * (week - 1))


async def setup(world, levels, **kw):
    world.clock.set(msk(2026, 11, 30, 9, 0))
    kw.setdefault("access_days", 300)
    return await create_user(world, levels=levels, start_date=START, **kw)


async def play(world, uid, week, done, **kw):
    return await play_week(world, uid, week_start(week), done, **kw)


async def dws(world, uid, week=None, direction=None):
    where = [DirectionWeek.user_id == uid]
    if week is not None:
        where.append(DirectionWeek.program_week == week)
    if direction:
        where.append(DirectionWeek.direction_code == direction)
    return await db_all(world, DirectionWeek, *where, order=DirectionWeek.id)


async def one_dw(world, uid, week, direction):
    (row,) = await dws(world, uid, week, direction)
    return row


async def offers(world, uid, kind=None, status=None):
    where = [ProgressOffer.user_id == uid]
    if kind:
        where.append(ProgressOffer.kind == kind)
    if status:
        where.append(ProgressOffer.status == status)
    return await db_all(world, ProgressOffer, *where, order=ProgressOffer.id)


async def answer(world, uid, offer_id, option):
    async with world.session_factory() as s:
        result = await prog.answer_offer(s, uid, offer_id, option, world.clock.now())
        await s.commit()
    return result


def week_summaries(world):
    return [m for m in world.sends() if "Итоги недели" in m.text]


WALK = {"activity.walk_20": {}}


# --- обычный чек-поинт, карточка, расписание ---------------------------------------------------------------------

async def test_normal_checkpoint_after_two_weeks_then_card_schedule_and_new_line_from_next_week(world):
    uid = await setup(world, {"activity.walk_30": {}})
    await play(world, uid, 1, {"activity": 6})
    (w1,) = await db_all(world, ProgramWeek, ProgramWeek.program_week == 1)
    assert (w1.days, w1.completed_days, w1.stage, w1.challenge_position) == (7, 6, 1, 8)
    assert (await one_dw(world, uid, 1, "activity")).outcome == "success"
    assert await assignments_of(world, uid, "setup", "scheduled") == []
    await play(world, uid, 2, {"activity": 6})
    row = await one_dw(world, uid, 2, "activity")
    assert (row.done, row.success, row.streak, row.outcome) == (6, True, 2, "checkpoint")

    (walk30,) = await assignments_of(world, uid, "active")
    assert walk30.checkpoint_week == 2
    (setup_a,) = await assignments_of(world, uid, "setup")
    assert setup_a.level_snapshot["key"] == "activity.walk_45" and setup_a.setup_step == "frequency"
    (event,) = await events_of(world, "checkpoint_reached")
    assert event.payload["level_key"] == "activity.walk_30" and event.payload["week"] == 2
    # сообщения: итог недели идёт раньше чек-поинта, у чек-поинта кнопка настройки карточки
    sent = await outbox_of(world)
    kinds = [m.kind for m in sent if m.ref_key.endswith(":2") or m.kind == "checkpoint"]
    assert kinds.index("week_summary") < kinds.index("checkpoint")
    checkpoint = next(m for m in sent if m.kind == "checkpoint")
    assert callbacks_of_json(checkpoint.reply_markup) == [f"pc:{setup_a.id}"]
    assert "Прогулка 45 минут" in checkpoint.body and "Прогулка 30 минут" in checkpoint.body

    # карточка завершена между закрытием недели 2 и первым чек-листом недели 3 → новый уровень с недели 3
    world.clock.set(msk(2026, 12, 15, 10, 0))
    result = await complete_card(world, setup_a.id)
    assert (result.status, result.starts_program_week, result.redraw_checklist_ids) == ("scheduled", 3, [])
    assert [a.status for a in await assignments_of(world, uid, "scheduled")] == ["scheduled"]
    assert (await events_of(world, "level_scheduled"))[0].payload["from_week"] == 3
    await assert_single_active(world, uid)
    (still,) = await assignments_of(world, uid, "active")
    assert still.id == walk30.id  # до начала недели 3 в чек-листе прежнее задание

    issued = await play(world, uid, 3, {"activity": 6})
    lines = await world.lines(issued[0].id)
    assert "Прогулка 45 минут" in lines[0].text
    old = await db_all(world, Assignment, Assignment.id == walk30.id)
    assert (old[0].status, old[0].close_reason, old[0].ended_week) == ("closed", "replaced", 3)
    assert (await assignments_of(world, uid, "active"))[0].id == setup_a.id
    assert (await one_dw(world, uid, 3, "activity")).level_key == "activity.walk_45"
    assert await db_all(world, HabitCheck) == []  # замена — не закреплённая привычка
    await assert_single_active(world, uid)


def callbacks_of_json(markup_json):
    return [b["callback_data"] for row in markup_json["inline_keyboard"] for b in row]


async def test_checkpoint_message_is_delivered_once_with_summary_first(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6})
    await play(world, uid, 2, {"activity": 6})
    assert [m.text for m in world.sends() if "Итоги недели 2" in m.text] == []  # ночь: итог ждёт 8:00
    await world.tick(msk(2026, 12, 15, 8, 0))
    await world.tick()
    texts = [m.text for m in world.sends() if "Итоги недели" in m.text or "Чек-поинт" in m.text]
    assert [("Итоги недели 1" in t, "Итоги недели 2" in t, "Чек-поинт" in t) for t in texts] == [
        (True, False, False), (False, True, False), (False, False, True)]
    assert all(m.state == "sent" and m.message_id for m in await outbox_of(world))


async def test_old_task_stays_as_holding_until_card_completed(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6})
    await play(world, uid, 2, {"activity": 6})
    await play(world, uid, 3, {"activity": 6})  # карточку не настраивали
    row = await one_dw(world, uid, 3, "activity")
    assert row.outcome == "holding" and row.success
    assert len(await events_of(world, "checkpoint_reached")) == 1
    assert len(await outbox_of(world, "checkpoint")) == 1
    assert await offers(world, uid) == []
    await assert_single_active(world, uid)
    # в итоге недели 3 — напоминание о карточке
    data = (await db_all(world, ProgramWeek, ProgramWeek.program_week == 3))[0].summary
    assert data["directions"][0]["change"]["type"] == "setup_pending"
    assert [p["title"] for p in data["pending_setup"]] == ["Силовая мини-тренировка"]
    async with world.session_factory() as s:
        pending = await prog.pending_setup_assignments(s, uid)
    assert [a.level_snapshot["key"] for a in pending] == ["activity.strength_mini"]


# --- ускоренный чек-поинт ------------------------------------------------------------------------------------------

async def test_accelerated_checkpoint_after_one_week(world):
    uid = await setup(world, {"activity.walk_20": {"already_doing": True}})
    (a,) = await assignments_of(world, uid, "active")
    assert a.accelerated and a.already_doing
    await play(world, uid, 1, {"activity": 6})
    row = await one_dw(world, uid, 1, "activity")
    assert row.outcome == "checkpoint" and row.accelerated
    (setup_a,) = await assignments_of(world, uid, "setup")
    assert setup_a.level_snapshot["key"] == "activity.strength_mini"
    # ускорение нового уровня: карточка «Уже делаю это» → один успешный неделя → чек-поинт
    await complete_card(world, setup_a.id, already_doing=True)
    await play(world, uid, 2, {"activity": 1})
    assert (await one_dw(world, uid, 2, "activity")).outcome == "checkpoint"
    assert (await one_dw(world, uid, 2, "activity")).level_key == "activity.strength_mini"


async def test_failed_accelerated_week_drops_acceleration_and_offers_keep_or_lower(world):
    uid = await setup(world, {"activity.walk_20": {"already_doing": True}})
    await play(world, uid, 1, {"activity": 4})
    row = await one_dw(world, uid, 1, "activity")
    assert row.outcome == "accelerated_failed" and not row.success
    (a,) = await assignments_of(world, uid, "active")
    assert not a.accelerated and a.already_doing  # «Уже делаю это» осталось историей нажатия
    assert (await events_of(world, "accelerated_dropped"))[0].assignment_id == a.id
    (offer,) = await offers(world, uid, "accelerated_failed")
    assert offer.options == ["keep", "f:3", "f:4", "f:5"] and offer.status == "open"
    msg = next(m for m in await outbox_of(world, "offer"))
    assert callbacks_of_json(msg.reply_markup) == [f"po:{offer.id}:f:3", f"po:{offer.id}:f:4", f"po:{offer.id}:f:5",
                                                    f"po:{offer.id}:keep"]
    assert all(len(c.encode()) <= 64 for c in callbacks_of_json(msg.reply_markup))
    # решение действует со следующей недели: частота 4 из 7 → успех на 4 даёт серию, но не чек-поинт
    result = await answer(world, uid, offer.id, "f:4")
    assert result.status == "ok" and "со следующей недели" in result.settle_text
    assert (await assignments_of(world, uid, "active"))[0].personal_per_week == 6  # ещё не применено
    await play(world, uid, 2, {"activity": 4})
    row2 = await one_dw(world, uid, 2, "activity")
    assert (row2.per_week, row2.success, row2.streak, row2.outcome) == (4, True, 1, "success")
    assert (await assignments_of(world, uid, "active"))[0].personal_per_week == 4
    assert (await events_of(world, "frequency_changed"))[0].payload["from_week"] == 2


# --- ступени частоты и снижение ------------------------------------------------------------------------------------------

async def test_raise_frequency_offers_every_two_weeks_and_applies_from_next_week(world):
    uid = await setup(world, {"activity.walk_20": {"frequency": 3}})
    await play(world, uid, 1, {"activity": 3})
    assert await offers(world, uid) == []
    await play(world, uid, 2, {"activity": 3})
    (offer,) = await offers(world, uid, "raise_frequency")
    assert offer.options == ["f:4", "f:5", "stay"] and offer.source_week == 2
    (a,) = await assignments_of(world, uid, "active")
    assert a.personal_per_week == 3
    assert (await answer(world, uid, offer.id, "f:5")).status == "ok"
    assert (await answer(world, uid, offer.id, "f:5")).status == "already"
    assert (await answer(world, uid, offer.id, "f:4")).status == "already"
    await play(world, uid, 3, {"activity": 5})
    assert (await one_dw(world, uid, 3, "activity")).per_week == 5
    await play(world, uid, 4, {"activity": 5})
    (second,) = await offers(world, uid, "raise_frequency", "open")
    assert second.options == ["f:6", "stay"] and second.source_week == 4
    await answer(world, uid, second.id, "stay")  # остаёмся на 5
    await play(world, uid, 5, {"activity": 5})
    await play(world, uid, 6, {"activity": 5})
    third = await offers(world, uid, "raise_frequency", "open")
    assert [o.source_week for o in third] == [6]  # повтор каждые 2 недели
    await answer(world, uid, third[0].id, "f:6")
    await play(world, uid, 7, {"activity": 6})
    await play(world, uid, 8, {"activity": 6})
    assert (await one_dw(world, uid, 8, "activity")).outcome == "checkpoint"
    await assert_single_active(world, uid)


async def test_week_with_misses_is_unsuccessful_and_resets_streak(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6})
    await play(world, uid, 2, {"activity": 5})  # одно «missed»/пустое — 5 из 6
    row = await one_dw(world, uid, 2, "activity")
    assert (row.done, row.success, row.streak, row.outcome) == (5, False, 0, "fail")
    await play(world, uid, 3, {"activity": 6})
    assert (await one_dw(world, uid, 3, "activity")).streak == 1  # серия идёт заново


async def test_two_low_weeks_offer_lower_plan_b_or_keep_and_reset_counter(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 2})
    assert await offers(world, uid) == []
    await play(world, uid, 2, {"activity": 1})
    (offer,) = await offers(world, uid, "low_performance")
    assert offer.options == ["f:3", "f:4", "f:5", "plan_b", "keep"]
    assert (await one_dw(world, uid, 2, "activity")).low_streak == 0
    await answer(world, uid, offer.id, "keep")
    await play(world, uid, 3, {"activity": 0})
    assert len(await offers(world, uid, "low_performance")) == 1  # счётчик сброшен: нужны ещё две недели
    await play(world, uid, 4, {"activity": 0})
    both = await offers(world, uid, "low_performance")
    assert [o.source_week for o in both] == [2, 4] and both[1].status == "open"


# --- План Б --------------------------------------------------------------------------------------------------------------------

async def test_plan_b_text_separate_success_and_return_offer(world):
    uid = await setup(world, {"activity.walk_20": {}, "nutrition.vegetables": {}})
    await play(world, uid, 1, {"activity": 1, "nutrition": 6})
    await play(world, uid, 2, {"activity": 1, "nutrition": 5})
    (offer,) = await offers(world, uid, "low_performance")
    assert offer.direction_code == "activity" and "plan_b" in offer.options
    await answer(world, uid, offer.id, "plan_b")
    issued = await play(world, uid, 3, {"activity": 6, "nutrition": 6})
    text = next(line.text for line in await world.lines(issued[0].id) if line.direction_code == "activity")
    assert text == "Прогулка 20 минут или 2 000 шагов · План Б: 10 минут или 1 000 шагов"
    row = await one_dw(world, uid, 3, "activity")
    assert (row.plan_b, row.outcome, row.plan_b_streak, row.streak, row.success) == (True, "plan_b", 1, 0, True)
    await play(world, uid, 4, {"activity": 6, "nutrition": 6})
    row = await one_dw(world, uid, 4, "activity")
    assert row.plan_b_streak == 2 and row.outcome == "plan_b"
    (back,) = await offers(world, uid, "plan_b_return")
    assert back.options == ["main", "stay"]
    # питание идёт своим чередом: у него чек-поинт на неделе 2 не получился (5 из 6), на неделях 3–4 holding не нужен
    await answer(world, uid, back.id, "main")
    assert [e.kind for e in await events_of(world) if e.kind.startswith("plan_b")] == ["plan_b_started", "plan_b_finished"]
    issued = await play(world, uid, 5, {"activity": 6, "nutrition": 6})
    text = next(line.text for line in await world.lines(issued[0].id) if line.direction_code == "activity")
    assert text == "Прогулка 20 минут или 2 000 шагов"
    row = await one_dw(world, uid, 5, "activity")
    assert (row.plan_b, row.outcome, row.streak) == (False, "success", 1)  # серия основного задания с нуля


async def test_plan_b_week_target_for_weekly_level_and_texts(world):
    from natrium.services import assignments as asg

    uid = await setup(world, {"activity.strength_twice": {"days": [1, 4]}})
    (a,) = await assignments_of(world, uid, "active")
    assert asg.week_target(a) == 2
    a.plan_b = True
    assert asg.week_target(a) == 1  # цель Плана Б
    snap = a.level_snapshot
    assert asg.render_line_text(snap, {}, plan_b=True).endswith(" · План Б: 1 раз в неделю")


# --- закрепление, замена и привычки -------------------------------------------------------------------------------------------

async def test_new_topic_consolidates_old_task_and_asks_about_habit_weekly(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    await play(world, uid, 1, {"nutrition": 6})
    await play(world, uid, 2, {"nutrition": 6})
    (setup_a,) = await assignments_of(world, uid, "setup")
    assert setup_a.level_snapshot["key"] == "nutrition.protein"
    world.clock.set(msk(2026, 12, 15, 10, 0))
    await complete_card(world, setup_a.id, frequency=6)
    await play(world, uid, 3, {"nutrition": 6})
    vegetables = (await db_all(world, Assignment, Assignment.level_snapshot["key"].astext == "nutrition.vegetables"))[0]
    assert (vegetables.status, vegetables.close_reason, vegetables.ended_week) == ("closed", "consolidated", 3)
    (check,) = await db_all(world, HabitCheck)
    assert (check.assignment_id, check.program_week, check.answer) == (vegetables.id, 3, None)
    msg = (await outbox_of(world, "habit_checks"))[0]
    assert msg.ref_key == f"habit_checks:{uid}:3"
    assert callbacks_of_json(msg.reply_markup) == [f"hc:{check.id}:y", f"hc:{check.id}:s", f"hc:{check.id}:n"]
    assert "2–3 порции овощей" in msg.body
    summary = next(m for m in await outbox_of(world, "week_summary") if m.ref_key.endswith(":3"))
    assert summary.id < msg.id
    async with world.session_factory() as s:
        res = await prog.answer_habit_check(s, uid, check.id, "y", world.clock.now())
        await s.commit()
        again = await prog.answer_habit_check(s, uid, check.id, "n", world.clock.now())
    assert res.status == "ok" and "держится" in res.text and res.reply_markup is None
    assert again.status == "already"
    # на следующей неделе привычка проверяется снова
    await play(world, uid, 4, {"nutrition": 6})
    assert [c.program_week for c in await db_all(world, HabitCheck)] == [3, 4]


async def test_superseded_habit_stops_being_checked(world):
    uid = await setup(world, {"sleep.wake_window_2h": {}})
    now = world.clock.now()
    async with world.session_factory() as s:  # закреплённая привычка той же темы, что и новое окно подъёма
        from tests.factories import add_assignment

        h = (await s.scalars(select(Assignment))).one()
        h.status, h.close_reason, h.ended_week, h.closed_at = "closed", "consolidated", 2, now
        await s.flush()
        await add_assignment(s, uid, "sleep.duration_7h", now=now)
        await s.commit()
    async with world.session_factory() as s:
        from natrium.models import Level
        from natrium.services import assignments as asg

        level = await s.scalar(select(Level).where(Level.key == "sleep.wake_window_1h"))
        card = await asg.create_next_assignment(s, uid, level)
        await s.commit()
        card_id = card.id
    await complete_card(world, card_id)
    await play(world, uid, 1, {"sleep": 6})
    habit = (await db_all(world, Assignment, Assignment.level_snapshot["key"].astext == "sleep.wake_window_2h"))[0]
    assert habit.close_reason == "superseded"
    checks = await db_all(world, HabitCheck)
    assert [c.assignment_id for c in checks] == [(await assignments_of(world, uid, "closed", direction="sleep"))[1].id]
    assert all(c.assignment_id != habit.id for c in checks)  # проверяется только длительность сна
    replaced = (await db_all(world, Assignment, Assignment.level_snapshot["key"].astext == "sleep.duration_7h"))[0]
    assert (replaced.status, replaced.close_reason) == ("closed", "consolidated")  # другая тема: закреплено
    await assert_single_active(world, uid)


# --- возврат привычки ---------------------------------------------------------------------------------------------------------------

async def test_return_habit_defers_current_task_keeps_progress_and_restores_after_reconsolidation(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    await play(world, uid, 1, {"nutrition": 6})
    await play(world, uid, 2, {"nutrition": 6})
    (card,) = await assignments_of(world, uid, "setup")
    world.clock.set(msk(2026, 12, 15, 10, 0))
    await complete_card(world, card.id, frequency=6)
    await play(world, uid, 3, {"nutrition": 0})  # белок: неуспех
    await play(world, uid, 4, {"nutrition": 6})  # белок: успех, серия 1 (чек-поинт нужен 2)
    protein = (await assignments_of(world, uid, "active"))[0]
    assert protein.level_snapshot["key"] == "nutrition.protein"
    assert (await one_dw(world, uid, 4, "nutrition")).streak == 1
    checks = await db_all(world, HabitCheck, order=HabitCheck.id)
    assert [c.program_week for c in checks] == [3, 4]
    async with world.session_factory() as s:
        r1 = await prog.answer_habit_check(s, uid, checks[0].id, "n", world.clock.now())
        assert r1.offer_id is None
        r2 = await prog.answer_habit_check(s, uid, checks[1].id, "n", world.clock.now())
        await s.commit()
    assert r2.offer_id is not None
    (offer,) = await offers(world, uid, "habit_slipping")
    assert offer.options == ["tips", "return"] and offer.id == r2.offer_id
    await world.tick(world.clock.now() + timedelta(hours=8))  # ночью сообщения ждут утра
    assert any("не держится" in m.text and "советы" in m.text for m in world.sends())

    tips = await answer(world, uid, offer.id, "tips")
    assert tips.status == "ok" and "Зачем это нужно" in tips.settle_text
    assert callbacks_of(tips.reply_markup) == [f"po:{offer.id}:return"]
    assert (await offers(world, uid, "habit_slipping"))[0].status == "open"

    result = await answer(world, uid, offer.id, "return")
    assert result.status == "ok" and "вернётся" in result.settle_text
    (copy,) = await assignments_of(world, uid, "scheduled")
    assert copy.return_of_assignment_id is not None and copy.level_snapshot["key"] == "nutrition.vegetables"
    assert copy.starts_program_week == 5 and (copy.personal_per_week, copy.accelerated) == (6, False)
    assert (await events_of(world, "habit_returned"))[0].assignment_id == copy.id
    assert (await answer(world, uid, offer.id, "return")).status == "already"

    await play(world, uid, 5, {"nutrition": 6})
    deferred = await assignments_of(world, uid, "deferred")
    assert [a.id for a in deferred] == [protein.id] and deferred[0].resume_week is None
    assert (await assignments_of(world, uid, "active"))[0].id == copy.id
    assert (await one_dw(world, uid, 5, "nutrition")).is_return
    await assert_single_active(world, uid)
    assert len(await db_all(world, HabitCheck)) == 2  # пока идёт возврат, привычка не проверяется

    await play(world, uid, 6, {"nutrition": 6})
    assert (await one_dw(world, uid, 6, "nutrition")).outcome == "checkpoint"
    assert (await events_of(world, "habit_reconsolidated"))[0].assignment_id == copy.id
    assert len(await outbox_of(world, "checkpoint")) == 1  # у копии-возврата нет следующего уровня
    assert await assignments_of(world, uid, "setup") == []

    issued = await play(world, uid, 7, {"nutrition": 6})
    restored = (await db_all(world, Assignment, Assignment.id == protein.id))[0]
    assert restored.status == "active" and restored.resume_week is None
    closed_copy = (await db_all(world, Assignment, Assignment.id == copy.id))[0]
    assert (closed_copy.status, closed_copy.close_reason, closed_copy.ended_week) == ("closed", "reconsolidated", 7)
    row = await one_dw(world, uid, 7, "nutrition")
    assert row.assignment_id == protein.id and row.level_key == "nutrition.protein"
    assert (row.streak, row.outcome) == (2, "checkpoint")  # прогресс (серия 1 до возврата) сохранён
    assert "Белок" in (await world.lines(issued[0].id))[0].text
    await assert_single_active(world, uid)
    # после повторного закрепления привычка снова проверяется
    assert [c.program_week for c in await db_all(world, HabitCheck, order=HabitCheck.id)] == [3, 4, 7]


async def test_return_is_denied_while_card_is_pending(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    await play(world, uid, 1, {"nutrition": 6})
    await play(world, uid, 2, {"nutrition": 6})
    await play(world, uid, 3, {"nutrition": 0})
    async with world.session_factory() as s:
        veg = (await s.scalars(select(Assignment).where(Assignment.status == "active"))).one()
        offer = ProgressOffer(user_id=uid, assignment_id=veg.id, direction_code="nutrition", kind="habit_slipping",
                              source_week=3, options=["tips", "return"], status="open")
        veg.status, veg.close_reason, veg.ended_week = "closed", "consolidated", 3
        s.add(offer)
        await s.commit()
        offer_id = offer.id
    result = await answer(world, uid, offer_id, "return")  # в направлении ещё стоит карточка нового уровня
    assert result.status == "ok" and "не получится" in result.settle_text and result.reply_markup is not None
    assert (await offers(world, uid, "habit_slipping"))[0].status == "open"
    assert await assignments_of(world, uid, "scheduled") == []


# --- полное прохождение направления ---------------------------------------------------------------------------------------------

async def _eff(world, uid):
    async with world.session_factory() as s:
        return await prog.effective_week(s, uid)


async def test_activity_direction_through_all_levels_to_maintenance(world):
    uid = await setup(world, {"activity.walk_20": {"already_doing": True}})
    async with world.session_factory() as s:  # два других направления «уже пройдены»: последнее закроет программу
        from natrium.services.events import record_event

        for code in ("nutrition", "sleep"):
            await record_event(s, user_id=uid, kind="direction_completed", event_key=f"direction_completed:{uid}:{code}",
                               occurred_at=world.clock.now(), payload={})
        await s.commit()
    needs = [6, 1, 6, 6, 2, 2, 6, 6, 4]
    keys = ["walk_20", "strength_mini", "walk_30", "walk_45", "additional_training", "strength_twice",
            "walk_60", "walk_75", "combined_training"]
    for week, (need, key) in enumerate(zip(needs, keys), 1):
        workout_types = ("strength", "strength", "other", "other") if key == "combined_training" else ()
        await play(world, uid, week, {"activity": need}, workout_types=workout_types)
        row = await one_dw(world, uid, week, "activity")
        assert (row.level_key, row.level_position, row.outcome) == (f"activity.{key}", week, "checkpoint"), week
        await assert_single_active(world, uid)
        if week < 9:
            (card,) = await assignments_of(world, uid, "setup")
            assert card.level_snapshot["key"] == f"activity.{keys[week]}"
            await complete_card(world, card.id, already_doing=True, frequency=4 if week == 8 else None)
        if week == 6:
            kinds = [e.kind for e in await events_of(world) if e.kind in ("advanced_unlocked", "direction_main_completed")]
            assert kinds == ["advanced_unlocked", "direction_main_completed"]
        if week == 4:
            stage = (await db_all(world, ProgramWeek, ProgramWeek.program_week == 4))[0].summary["stage_summary"]
            assert (stage["stage"], stage["name"], stage["weeks"], stage["days"]) == (1, "Фундамент", [1, 2, 3, 4], 28)
            activity = next(d for d in stage["directions"] if d["code"] == "activity")
            assert (activity["done"], activity["level_position"]) == (6 + 1 + 6 + 6, 4)
            assert [c["week"] for c in stage["checkpoints"]] == [1, 2, 3, 4]
            assert len(await events_of(world, "stage_completed")) == 1
    # поддержание: нового уровня нет, задание уходит в привычки со следующей невыданной недели
    (last,) = await assignments_of(world, uid, "active")
    assert last.level_snapshot["key"] == "activity.combined_training" and last.closes_at_week == 10
    assert last.pending_close_reason == "consolidated" and await assignments_of(world, uid, "setup") == []
    assert len(await events_of(world, "direction_completed")) == 3 and len(await events_of(world, "program_completed")) == 1
    final = (await outbox_of(world, "checkpoint"))[-1].body
    assert "Направление «Активность» пройдено" in final and "Все три направления" in final
    assert len(await events_of(world, "stage_completed")) == 2
    issued = await play(world, uid, 10, {})
    assert len(issued) == 7 and [await world.lines(c.id) for c in issued] == [[]] * 7  # строки направления больше нет
    assert await assignments_of(world, uid, "active") == []
    habit = (await db_all(world, Assignment, Assignment.level_snapshot["key"].astext == "activity.combined_training"))[0]
    assert (habit.status, habit.close_reason, habit.ended_week) == ("closed", "consolidated", 10)
    checks = await db_all(world, HabitCheck, HabitCheck.program_week == 10)
    assert habit.id in [c.assignment_id for c in checks]  # проверка привычек в поддержании идёт
    # замененные/вытесненные задания в проверку не попадают
    reasons = {a.id: a.close_reason for a in await assignments_of(world, uid, "closed")}
    assert all(reasons[c.assignment_id] == "consolidated" for c in checks)
    assert (await _eff(world, uid)).week == 11


async def test_directions_progress_independently(world):
    world.clock.set(msk(2026, 11, 30, 9, 0))
    levels = {"nutrition.vegetables": {}, "sleep.wake_window_2h": {}, "activity.walk_20": {"already_doing": True}}
    uid = await create_user(world, levels=levels, start_date=START, access_days=300)
    await play(world, uid, 1, {"activity": 6, "nutrition": 6, "sleep": 3})
    (activity_card,) = await assignments_of(world, uid, "setup", direction="activity")
    await complete_card(world, activity_card.id, already_doing=True)
    await play(world, uid, 2, {"activity": 1, "nutrition": 6, "sleep": 3})
    cards = {a.direction_code: a for a in await assignments_of(world, uid, "setup")}
    assert set(cards) == {"activity", "nutrition"}  # у сна чек-поинта нет: 3 из 6 дважды
    assert cards["activity"].level_snapshot["key"] == "activity.walk_30"
    await complete_card(world, cards["nutrition"].id, frequency=6)  # карточку активности оставляем «на потом»
    issued = await play(world, uid, 3, {}, close=False)
    keys = {d: (await one_dw(world, uid, 3, d)) for d in ("activity", "nutrition", "sleep")}
    assert {d: r.level_key for d, r in keys.items()} == {
        "activity": "activity.strength_mini", "nutrition": "nutrition.protein", "sleep": "sleep.wake_window_2h"}
    assert (keys["activity"].level_position, keys["nutrition"].level_position, keys["sleep"].level_position) == (2, 2, 1)
    assert len(await world.lines(issued[0].id)) == 3
    await assert_single_active(world, uid)
    assert [a.direction_code for a in await assignments_of(world, uid, "setup")] == ["activity"]


# --- когда неделя закрывается ---------------------------------------------------------------------------------------------------

async def test_unclosed_last_day_does_not_close_week_until_deadline(world):
    uid = await setup(world, WALK)
    issued = await play(world, uid, 1, {"activity": 6}, close=False)
    last = issued[-1]
    assert last.week_day == 7
    await world.tick(last.deadline_at - timedelta(seconds=1))
    assert await db_all(world, ProgramWeek) == [] and await flow_outbox(world) == []
    await world.tick(last.deadline_at)
    (week,) = await db_all(world, ProgramWeek)
    assert week.program_week == 1 and week.closed_at == last.deadline_at
    assert [(r.done, r.closed_at) for r in await dws(world, uid, 1)] == [(6, last.deadline_at)]


async def test_week_closes_only_after_every_checklist_is_closed_and_in_order(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6}, close=False)
    async with world.session_factory() as s:  # день 3 «завис» незакрытым (например, сбой планировщика)
        from natrium.models import Checklist

        c3 = await s.scalar(select(Checklist).where(Checklist.user_id == uid, Checklist.week_day == 3))
        c3.closed_at = None
        await s.commit()
    async with world.session_factory() as s:
        assert await prog.close_due_weeks(s, uid, msk(2026, 12, 20)) == []
    async with world.session_factory() as s:
        # когда все закрыты — закрывается ровно один раз
        from natrium.models import Checklist

        for cl in (await s.scalars(select(Checklist).where(Checklist.closed_at.is_(None)))).all():
            cl.closed_at = msk(2026, 12, 20)
        await s.commit()
    async with world.session_factory() as s:
        assert await prog.close_due_weeks(s, uid, msk(2026, 12, 20)) == [1]
        assert await prog.close_due_weeks(s, uid, msk(2026, 12, 20)) == []
        await s.commit()


async def test_access_expiry_mid_week_waits_for_renewal_then_closes_with_seven_days(world):
    from natrium.services.access import grant_access

    uid = await setup(world, WALK, access_days=3)  # доступ до 3 декабря 09:00: чек-листы за 30 ноября – 2 декабря
    for report in (date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 2)):
        await world.tick(slot_of(report, MORNING, time(8, 30)))
    await world.tick(msk(2026, 12, 12, 12, 0))  # давно прошли дедлайны всех трёх выданных чек-листов
    assert len(await world.checklists(uid)) == 3
    assert await db_all(world, ProgramWeek) == [] and await db_all(world, DirectionWeek) != []
    world.clock.set(msk(2026, 12, 12, 13, 0))
    async with world.session_factory() as s:
        await grant_access(s, user_id=uid, request_key="renewal-key-0000000000", now=world.clock.now())
        await s.commit()
    for report in (date(2026, 12, 12), date(2026, 12, 13), date(2026, 12, 14), date(2026, 12, 15)):
        await world.tick(slot_of(report, MORNING, time(8, 30)))
    checklists = await world.checklists(uid)
    assert [c.program_day_index for c in checklists] == [1, 2, 3, 4, 5, 6, 7]
    assert await db_all(world, ProgramWeek) == []  # день 7 ещё не закрыт
    await world.tick(checklists[-1].deadline_at)
    (week,) = await db_all(world, ProgramWeek)
    assert (week.program_week, week.days) == (1, 7)
    assert week.first_report_date == date(2026, 11, 30) and week.last_report_date == checklists[-1].report_date


async def test_summary_is_sent_after_access_ended(world):
    uid = await setup(world, WALK, access_days=7)  # до 7 декабря 09:00
    await play(world, uid, 1, {"activity": 6})
    await world.tick(msk(2026, 12, 8, 8, 0))
    assert len(week_summaries(world)) == 1


async def test_repeated_and_parallel_ticks_make_one_week_one_summary_one_offer(world):
    uid = await setup(world, {"activity.walk_20": {"already_doing": True}})
    issued = await play(world, uid, 1, {"activity": 3}, close=False)
    world.clock.set(issued[-1].deadline_at)
    await asyncio.gather(world.tick(), world.tick(), world.tick())
    await world.tick()
    assert len(await db_all(world, ProgramWeek)) == 1
    assert len(await dws(world, uid, 1)) == 1
    assert len(await outbox_of(world, "week_summary")) == 1 and len(await offers(world, uid)) == 1
    assert len(await events_of(world, "week_closed")) == 1
    world.clock.set(msk(2026, 12, 8, 8, 0))
    await asyncio.gather(world.tick(), world.tick(), world.tick())
    await world.tick()
    assert len(week_summaries(world)) == 1
    assert len([m for m in world.sends() if "Ускоренная неделя не получилась" in m.text]) == 1
    async with world.session_factory() as s:  # прямой повтор сервиса
        assert await prog.close_due_weeks(s, uid, world.clock.now()) == []


# --- смена режима на границе недели ------------------------------------------------------------------------------------------------------

async def _switch_to_evening(world, uid, at=time(20, 0)):
    async with world.session_factory() as s:
        profile = await s.get(UserProfile, uid)
        profile.checklist_mode, profile.checklist_time = EVENING, at
        await s.commit()


async def _week_2_open_then_week_3_day_1_issued(world, uid):
    await play(world, uid, 1, {"activity": 6})
    await play(world, uid, 2, {"activity": 6}, close=False)
    world.clock.set(msk(2026, 12, 14, 9, 0))
    await _switch_to_evening(world, uid)
    await world.tick(msk(2026, 12, 14, 20, 0))
    cls = await world.checklists(uid)
    assert (cls[-1].program_week, cls[-1].week_day, cls[-1].mode) == (3, 1, EVENING)
    assert await db_all(world, ProgramWeek, ProgramWeek.program_week == 2) == []  # день 7 недели 2 ещё открыт
    return cls[-1]


async def test_mode_switch_decision_applies_to_started_next_week_with_rebind(world):
    uid = await setup(world, {"activity.walk_30": {}})
    day1 = await _week_2_open_then_week_3_day_1_issued(world, uid)
    eff = await _eff(world, uid)
    assert (eff.week, eff.latest, eff.started) == (3, 3, True)
    await world.tick(msk(2026, 12, 15, 0, 0))  # дедлайн дня 7 недели 2: закрытие недели, чек-поинт
    (card,) = await assignments_of(world, uid, "setup")
    assert (await _eff(world, uid)).started
    world.clock.set(msk(2026, 12, 15, 10, 0))  # ни один день недели 3 ещё не закрыт
    result = await complete_card(world, card.id)
    assert (result.status, result.starts_program_week, result.redraw_checklist_ids) == ("scheduled", 3, [day1.id])
    (line,) = await world.lines(day1.id)
    assert "Прогулка 45 минут" in line.text and line.assignment_id == card.id and line.answer is None
    old = (await db_all(world, Assignment, Assignment.level_snapshot["key"].astext == "activity.walk_30"))[0]
    assert (old.status, old.close_reason, old.ended_week) == ("closed", "replaced", 3)
    assert (await one_dw(world, uid, 3, "activity")).level_key == "activity.walk_45"
    assert (await assignments_of(world, uid, "active"))[0].id == card.id
    await assert_single_active(world, uid)
    # нажатие по уже выданной кнопке засчитывается новому заданию
    await mark(world, uid, line.id, "d")
    assert (await prog_done(world, card.id)) == 1


async def prog_done(world, assignment_id):
    from natrium.services.checklists import week_done_counts

    async with world.session_factory() as s:
        return (await week_done_counts(s, 1, 3)).get(assignment_id, 0)


async def test_answered_line_keeps_text_but_counts_for_new_assignment_on_rebind(world):
    uid = await setup(world, {"activity.walk_30": {}})
    day1 = await _week_2_open_then_week_3_day_1_issued(world, uid)
    (line,) = await world.lines(day1.id)
    await mark(world, uid, line.id, "d")  # отмечено до закрытия недели 2 по старому заданию
    await world.tick(msk(2026, 12, 15, 0, 0))
    (card,) = await assignments_of(world, uid, "setup")
    world.clock.set(msk(2026, 12, 15, 10, 0))
    await complete_card(world, card.id)
    (line,) = await world.lines(day1.id)
    assert line.answer == "done" and line.text == "Прогулка 30 минут или 3 000 шагов" and line.assignment_id == card.id
    assert await prog_done(world, card.id) == 1


async def test_card_completed_after_first_day_of_next_week_closed_starts_from_week_after(world):
    uid = await setup(world, {"activity.walk_30": {}})
    day1 = await _week_2_open_then_week_3_day_1_issued(world, uid)
    await world.tick(msk(2026, 12, 15, 0, 0))
    (card,) = await assignments_of(world, uid, "setup")
    await world.tick(msk(2026, 12, 15, 12, 0))  # дедлайн дня 1 недели 3: день окончателен
    assert (await _eff(world, uid)).week == 4 and not (await _eff(world, uid)).started
    world.clock.set(msk(2026, 12, 15, 13, 0))
    result = await complete_card(world, card.id)
    assert (result.starts_program_week, result.redraw_checklist_ids) == (4, [])
    (active,) = await assignments_of(world, uid, "active")
    assert active.level_snapshot["key"] == "activity.walk_30"  # старое задание — holding до недели 4
    (line,) = await world.lines(day1.id)
    assert "Прогулка 30 минут" in line.text
    await world.tick(msk(2026, 12, 15, 20, 0))  # день 2 недели 3: всё ещё прежняя строка
    day2 = await world.checklist(uid, date(2026, 12, 15))
    assert "Прогулка 30 минут" in (await world.lines(day2.id))[0].text
    (still,) = await assignments_of(world, uid, "scheduled")
    assert still.starts_program_week == 4 and still.id == card.id


async def test_effective_week_states(world):
    uid = await setup(world, WALK)
    eff = await _eff(world, uid)
    assert (eff.week, eff.latest, eff.started) == (1, 0, False)
    await world.tick(slot_of(START, MORNING, time(8, 30)))
    eff = await _eff(world, uid)
    assert (eff.week, eff.latest, eff.started) == (1, 1, True)
    await world.tick(msk(2026, 12, 2, 0, 0))  # день 1 закрыт
    eff = await _eff(world, uid)
    assert (eff.week, eff.latest, eff.started) == (2, 1, False)


# --- ночное окно и очередь сообщений ------------------------------------------------------------------------------------------------------

async def test_night_summary_waits_until_eight_local_time(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6})  # закрытие недели в 00:00 по Москве
    (msg,) = await outbox_of(world, "week_summary")
    assert msg.state == "pending"
    assert msg.not_before.astimezone(msk(2026, 1, 1).tzinfo) == msk(2026, 12, 8, 8, 0)
    await world.tick(msk(2026, 12, 8, 7, 59))
    assert week_summaries(world) == []
    await world.tick(msk(2026, 12, 8, 8, 0))
    assert len(week_summaries(world)) == 1
    assert (await outbox_of(world, "week_summary"))[0].state == "sent"


async def test_outbox_failures_are_classified_and_never_repeated_when_uncertain(world):
    uid = await setup(world, {"activity.walk_20": {"already_doing": True}})
    await play(world, uid, 1, {"activity": 3})  # итог + предложение
    assert len(await flow_outbox(world)) == 2
    world.rec.fail_next(SendMessage, retry_after(7))
    at = msk(2026, 12, 8, 8, 0)
    await world.tick(at)
    summary, offer = await flow_outbox(world)
    assert summary.state == "pending" and summary.not_before == at + timedelta(seconds=7)
    assert offer.state == "pending"  # порядок: пока итог ждёт, предложение пользователя не опережает его
    await world.tick(at + timedelta(seconds=7))
    assert [m.state for m in await flow_outbox(world)] == ["sent", "sent"]
    done = await flow_outbox(world)
    assert done[0].message_id < done[1].message_id  # итог ушёл раньше предложения


async def test_outbox_forbidden_failed_and_uncertain_not_repeated_and_recover(world, caplog):
    uid = await setup(world, {"activity.walk_20": {"already_doing": True}})
    await play(world, uid, 1, {"activity": 3})
    raw_error = "сеть упала"
    secret_marker = "synthetic-outbox-secret"
    network_error = TelegramNetworkError(
        method=SendMessage(chat_id=1, text="synthetic probe"),
        message=f"{raw_error}: {secret_marker}",
    )
    world.rec.fail_next(SendMessage, forbidden())
    world.rec.fail_next(SendMessage, network_error)
    await world.tick(msk(2026, 12, 8, 8, 0))
    summary, offer = await flow_outbox(world)
    assert (summary.state, offer.state) == ("failed", "uncertain")
    assert offer.last_error == "TelegramNetworkError"
    assert raw_error not in caplog.text
    assert secret_marker not in caplog.text
    sends = len(world.sends())
    await world.tick(msk(2026, 12, 8, 8, 30))
    await world.tick(msk(2026, 12, 8, 9, 30))
    assert len([m for m in world.sends() if "Итоги недели" in m.text or "Ускоренная" in m.text]) == 2  # ни одного повтора
    assert [m.state for m in await flow_outbox(world)] == ["failed", "uncertain"]
    # падение процесса посреди отправки: sending → uncertain и не отправляется заново
    async with world.session_factory() as s:
        row = (await s.scalars(select(BotOutbox).where(BotOutbox.kind == "week_summary"))).first()
        row.state = "sending"
        await s.commit()
    await world.new_scheduler().recover()
    assert [m.state for m in await flow_outbox(world)] == ["uncertain", "uncertain"]
    await world.tick(msk(2026, 12, 8, 10, 0))
    assert len(world.sends()) - sends <= 1  # только чек-листы новой недели


# --- ответы на предложения: ограничения ---------------------------------------------------------------------------------------------------------

async def test_offer_validation_ownership_options_and_expiry(world):
    uid = await setup(world, {"activity.walk_20": {"frequency": 3}})
    await play(world, uid, 1, {"activity": 3})
    await play(world, uid, 2, {"activity": 3})
    (offer,) = await offers(world, uid, "raise_frequency")
    assert (await answer(world, uid, offer.id, "f:6")).status == "denied"  # такого варианта нет
    assert (await answer(world, uid, offer.id, "plan_b")).status == "denied"
    async with world.session_factory() as s:
        assert (await prog.answer_offer(s, uid + 1, offer.id, "f:4", world.clock.now())).status == "denied"
        assert (await prog.answer_offer(s, uid, 9999, "f:4", world.clock.now())).status == "denied"
    async with world.session_factory() as s:  # задание уже не активно → предложение неактуально
        (a,) = (await s.scalars(select(Assignment).where(Assignment.status == "active"))).all()
        a.status = "deferred"
        await s.commit()
    assert (await answer(world, uid, offer.id, "f:4")).status == "expired"
    assert (await answer(world, uid, offer.id, "f:4")).status == "expired"
    assert (await offers(world, uid, "raise_frequency"))[0].status == "expired"


async def test_new_offer_of_same_kind_expires_the_old_one(world):
    uid = await setup(world, {"activity.walk_20": {"frequency": 3}})
    for week in (1, 2, 3, 4):
        await play(world, uid, week, {"activity": 3})
    first, second = await offers(world, uid, "raise_frequency")
    assert (first.status, second.status) == ("expired", "open") and (first.source_week, second.source_week) == (2, 4)
    assert (await answer(world, uid, first.id, "f:4")).status == "expired"


async def test_frequency_decision_in_started_week_applies_immediately_and_redraws(world):
    """Решение, пока в неделе M нет закрытых дней, действует сразу: строки перерисовываются, условия обновляются."""
    uid = await setup(world, {"activity.walk_20": {"frequency": 3}})
    await play(world, uid, 1, {"activity": 3})
    issued2 = await play(world, uid, 2, {"activity": 3}, close=False)
    assert issued2  # неделя 2 не закрыта
    # иллюстрация «неделя уже начата»: вместо раннего закрытия берём предложение первой недели
    async with world.session_factory() as s:
        a = (await s.scalars(select(Assignment).where(Assignment.status == "active"))).one()
        offer = ProgressOffer(user_id=uid, assignment_id=a.id, direction_code="activity", kind="low_performance",
                              source_week=1, options=["plan_b", "keep"], status="open")
        s.add(offer)
        await s.commit()
        offer_id = offer.id
    # в неделе 2 уже закрылись дни → E = 3: изменение откладывается
    await world.tick(issued2[-1].deadline_at - timedelta(hours=1))
    eff = await _eff(world, uid)
    assert not eff.started and eff.week == 3
    result = await answer(world, uid, offer_id, "plan_b")
    assert result.status == "ok" and result.redraw_checklist_ids == []
    (a,) = await assignments_of(world, uid, "active")
    assert not a.plan_b and a.pending_terms == {"plan_b": True, "from_week": 3}


async def test_plan_b_decision_in_started_week_rebinds_unanswered_lines(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6})
    await play(world, uid, 2, {"activity": 6}, close=False)
    await world.tick(msk(2026, 12, 15, 0, 0))  # закрытие недели 2, чек-поинт, карточка
    # дальше неделя 3 «начата»: выдан чек-лист дня 1
    await world.tick(msk(2026, 12, 15, 8, 30))
    day1 = await world.checklist(uid, date(2026, 12, 14))
    assert day1.program_week == 3 and day1.week_day == 1
    async with world.session_factory() as s:
        a = (await s.scalars(select(Assignment).where(Assignment.status == "active"))).one()
        offer = ProgressOffer(user_id=uid, assignment_id=a.id, direction_code="activity", kind="low_performance",
                              source_week=2, options=["plan_b", "keep"], status="open")
        s.add(offer)
        await s.commit()
        offer_id = offer.id
    eff = await _eff(world, uid)
    assert eff.started and eff.week == 3
    result = await answer(world, uid, offer_id, "plan_b")
    assert result.status == "ok" and result.redraw_checklist_ids == [day1.id]
    assert "уже на этой неделе" in result.settle_text
    (line,) = await world.lines(day1.id)
    assert line.text.endswith("План Б: 10 минут или 1 000 шагов")
    assert (await one_dw(world, uid, 3, "activity")).plan_b is True


# --- мини-челлендж -----------------------------------------------------------------------------------------------------------------------------------

async def test_mini_challenge_queue_and_completion_rules(world):
    uid = await setup(world, WALK)
    async with world.session_factory() as s:
        weeks = range(1, 19)
        positions = [(await prog.challenge_for_week(s, uid, w)).position for w in weeks]
        assert positions == [8, 10, 12, 14, 15, 16, 17, 18, *range(19, 27), 19, 20]
        await s.rollback()
    await play(world, uid, 1, {"activity": 6})
    summary = (await outbox_of(world, "week_summary"))[0]
    assert callbacks_of_json(summary.reply_markup) == ["mc:1"]
    assert "Мини-челлендж недели 1" in summary.body and "новый вид активности" in summary.body
    await play(world, uid, 2, {}, close=False, days=1)
    async with world.session_factory() as s:
        cur = await prog.current_challenge(s, uid)
        assert (cur.week, cur.position, cur.completed) == (2, 10, False)
        assert (await prog.complete_challenge(s, uid, 2, world.clock.now())).status == "ok"
        assert (await prog.complete_challenge(s, uid, 2, world.clock.now())).status == "already"
        assert (await prog.complete_challenge(s, uid, 1, world.clock.now())).status == "ok"  # предыдущая неделя
        assert (await prog.complete_challenge(s, uid, 3, world.clock.now())).status == "unavailable"
        assert (await prog.complete_challenge(s, uid, 0, world.clock.now())).status == "unavailable"
        assert (await prog.current_challenge(s, uid)).completed
        await s.commit()
    events = await events_of(world, "challenge_completed")
    assert [e.event_key for e in events] == [f"challenge_completed:{uid}:2", f"challenge_completed:{uid}:1"]


# --- итог недели и сообщение -----------------------------------------------------------------------------------------------------------------------------------

async def test_week_summary_data_and_message_content(world):
    uid = await setup(world, {"activity.walk_20": {}, "nutrition.vegetables": {}})
    async with world.session_factory() as s:
        profile = await s.get(UserProfile, uid)
        profile.goal_short = "Ходить <b>каждый</b> день"
        await s.commit()
    await play(world, uid, 1, {"activity": 6, "nutrition": 4})
    await play(world, uid, 2, {"activity": 6, "nutrition": 5})
    data = (await db_all(world, ProgramWeek, ProgramWeek.program_week == 2))[0].summary
    act = next(d for d in data["directions"] if d["code"] == "activity")
    nut = next(d for d in data["directions"] if d["code"] == "nutrition")
    assert (act["done"], act["per_week"], act["success"], act["prev_done"], act["outcome"]) == (6, 6, True, 6, "checkpoint")
    assert act["change"]["type"] == "new_level" and act["change"]["title"] == "Силовая мини-тренировка"
    assert (nut["done"], nut["prev_done"], nut["success"], nut["change"]) == (5, 4, False, None)
    assert (data["days"], data["completed_days"], data["challenge"]["week"]) == (7, 5, 2)
    summary = next(m for m in await outbox_of(world, "week_summary") if m.ref_key.endswith(":2"))
    assert "Итоги недели 2" in summary.body and "Заполнено дней: 5 из 7" in summary.body
    assert "<b>5 из 6</b>" in summary.body and "на прошлой неделе: 4" in summary.body
    assert "Новое задание: «Силовая мини-тренировка»" in summary.body
    checkpoint = next(m for m in await outbox_of(world, "checkpoint"))
    assert "Ходить &lt;b&gt;каждый&lt;/b&gt; день" in checkpoint.body  # цель человека экранирована


async def test_week_summary_sections_registry_extends_message(world):
    from natrium.services import progression_messages as pm

    async def points(session, user_id, data):
        return f"⭐ неделя {data['week']}"

    pm.WEEK_SUMMARY_SECTIONS.append(points)
    try:
        uid = await setup(world, WALK)
        await play(world, uid, 1, {"activity": 6})
    finally:
        pm.WEEK_SUMMARY_SECTIONS.remove(points)
    assert "⭐ неделя 1" in (await outbox_of(world, "week_summary"))[0].body


async def test_week_events_for_rewards(world):
    uid = await setup(world, WALK)
    issued = await play(world, uid, 1, {"activity": 7})
    kinds = [e.kind for e in await events_of(world)]
    assert kinds.count("week_closed") == 1 and kinds.count("week_goal_met") == 1
    (closed,) = await events_of(world, "week_closed")
    assert closed.payload["directions"]["activity"] == {"done": 7, "per_week": 6, "success": True, "outcome": "success"}
    assert (closed.payload["days"], closed.payload["completed_days"], closed.payload["stage"]) == (7, 7, 1)
    assert len(await events_of(world, "perfect_week")) == 1  # все дни заполнены, цель выполнена
    assert issued


async def test_week_without_perfect_when_a_day_is_missed(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6})
    assert await events_of(world, "perfect_week") == []
