"""Состав строк, отметки, смена режима, закрытие по дедлайну (спецификация 10.3–10.6)."""

import asyncio
from datetime import date, time, timedelta

from aiogram.methods import AnswerCallbackQuery, EditMessageText
from sqlalchemy import select

from natrium.models import UserEvent, UserProfile
from natrium.services.checklists import mark_line, week_done_counts
from natrium.services.schedule import EVENING, MORNING
from tests.factories import create_user, msk, slot_of
from tests.telegram import text_update, tg_user

MEAL_PREP = {"nutrition.meal_prep": {"days": [5]}}  # суббота
START = date(2026, 11, 30)  # понедельник; утренний слот первого чек-листа — вторник 1 декабря 8:30


async def _setup(world, levels=None, *, mode=MORNING, at=time(8, 30), start=START, **kw):
    world.clock.set(msk(2026, 11, 30, 9, 0))
    return await create_user(world, mode=mode, checklist_time=at, levels=levels, start_date=start, **kw)


async def _issue(world, report: date, uid, mode=MORNING, at=time(8, 30)):
    await world.tick(slot_of(report, mode, at))
    return await world.checklist(uid, report)


async def _line_id(world, uid, report, direction):
    cl = await world.checklist(uid, report)
    return next(line.id for line in await world.lines(cl.id) if line.direction_code == direction)


async def _answers(world, uid, report):
    cl = await world.checklist(uid, report)
    return {line.direction_code: line.answer for line in await world.lines(cl.id)}


async def _events(world, kind=None):
    async with world.session_factory() as s:
        stmt = select(UserEvent)
        if kind:
            stmt = stmt.where(UserEvent.kind == kind)
        return list((await s.scalars(stmt.order_by(UserEvent.id))).all())


def _callbacks(msg):
    return [b.callback_data for row in msg.reply_markup.inline_keyboard for b in row]


# --- 10.3 недельные строки ----------------------------------------------------------------------

async def test_saturday_meal_prep_planned_only_on_plan_day(world):
    uid = await _setup(world, MEAL_PREP)
    kinds = {}
    for i in range(7):  # пн 30 нояб … вс 6 дек (отчётные даты)
        report = START + timedelta(days=i)
        cl = await _issue(world, report, uid)
        (line,) = await world.lines(cl.id)
        kinds[report] = (line.kind, line.required)
    assert kinds[date(2026, 12, 5)] == ("weekly_planned", True)  # суббота, приходит в вс утром
    assert all(v == ("weekly_offplan", False) for d, v in kinds.items() if d != date(2026, 12, 5))
    sat = await world.checklist(uid, date(2026, 12, 5))
    assert sat.scheduled_for == msk(2026, 12, 6, 8, 30)
    sat_line = (await world.lines(sat.id))[0]
    assert "Заготовки еды на 3–7 дней" in sat_line.text and "по плану" not in sat_line.text
    mon = (await world.lines((await world.checklist(uid, START)).id))[0]
    assert mon.text.endswith("— по плану в субботу")
    # у внеплановой строки одна кнопка «Уже сделано», у плановой три
    checklist_msgs = [m for m in world.sends() if m.reply_markup and any(c.startswith("cl:") for c in _callbacks(m))]  # без карточек контента
    first_msg = checklist_msgs[0]
    assert _callbacks(first_msg) == [f"cl:{mon.id}:e", "mc:1"]
    assert [b.text for b in first_msg.reply_markup.inline_keyboard[0]] == ["🥦 ✅ Уже сделано"]
    last_msg = checklist_msgs[5]  # чек-лист за субботу
    assert [c.split(":")[2] for c in _callbacks(last_msg) if c.startswith("cl:")] == ["d", "f", "p"]
    rows = last_msg.reply_markup.inline_keyboard
    assert [[b.text for b in row] for row in rows] == [["🥦 ✅ Сделано", "🥦 ➖ Не получилось"], ["🥦 ↪️ Перенести на завтра"], ["🎯 Мини-челлендж выполнен · +50"]]


async def test_early_done_removes_line_until_next_program_week(world):
    uid = await _setup(world, MEAL_PREP)
    thu = date(2026, 12, 3)
    for i in range(4):
        await _issue(world, START + timedelta(days=i), uid)
    line_id = await _line_id(world, uid, thu, "nutrition")
    await world.press(f"cl:{line_id}:e")
    assert (await _answers(world, uid, thu)) == {"nutrition": "done"}
    # пт, сб, вс (отчётные 4–6 дек): цель 1 выполнена — строк нет, чек-листы за эти дни существуют
    for report in (date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 6)):
        cl = await _issue(world, report, uid)
        assert cl is not None and await world.lines(cl.id) == []
    # следующая программная неделя (индекс 8): строка вернулась
    cl8 = await _issue(world, date(2026, 12, 7), uid)
    assert (cl8.program_day_index, cl8.program_week, cl8.week_day) == (8, 2, 1)
    (line,) = await world.lines(cl8.id)
    assert line.kind == "weekly_offplan"
    assert (await world.checklist(uid, thu)).completed_at is not None  # offplan «Уже сделано» не обязателен


async def test_postpone_from_saturday_to_sunday(world):
    uid = await _setup(world, MEAL_PREP)
    for i in range(6):
        await _issue(world, START + timedelta(days=i), uid)
    sat = date(2026, 12, 5)
    line_id = await _line_id(world, uid, sat, "nutrition")
    await world.press(f"cl:{line_id}:p")
    events = await _events(world, "weekly_postponed")
    assert len(events) == 1 and events[0].payload == {"postponed_to": "2026-12-06"}
    (line,) = await world.lines((await world.checklist(uid, sat)).id)
    assert line.answer == "postponed" and line.postponed_to == date(2026, 12, 6)
    sun = await _issue(world, date(2026, 12, 6), uid)
    (sun_line,) = await world.lines(sun.id)
    assert sun_line.kind == "weekly_planned" and sun_line.required
    assert "по плану" not in sun_line.text
    await world.press(f"cl:{line_id}:p")  # повтор — без второго события
    assert len(await _events(world, "weekly_postponed")) == 1


async def test_postpone_into_existing_checklist_after_mode_switch(world):
    """Перенос в уже выданный чек-лист R+1: строка становится плановой, сообщение перерисовывается."""
    fri_plan = {"nutrition.meal_prep": {"days": [4]}, "activity.walk_20": {}}  # пятница + ежедневная прогулка
    uid = await _setup(world, fri_plan)
    await world.tick(msk(2026, 12, 5, 8, 30))  # утром в сб приходит чек-лист за пт (R = 4 дек)
    fri = date(2026, 12, 4)
    # в 9:00 в субботу переключаемся на вечерний режим 20:00 — за субботу придёт сегодня вечером
    world.clock.set(msk(2026, 12, 5, 9, 0))
    async with world.session_factory() as s:
        profile = await s.get(UserProfile, uid)
        profile.checklist_mode, profile.checklist_time = EVENING, time(20, 0)
        await s.commit()
    await world.tick(msk(2026, 12, 5, 20, 0))
    sat = await world.checklist(uid, date(2026, 12, 5))
    assert sat is not None and sat.mode == EVENING
    sat_line = next(ln for ln in await world.lines(sat.id) if ln.direction_code == "nutrition")
    assert sat_line.kind == "weekly_offplan" and not sat_line.required
    line_id = await _line_id(world, uid, fri, "nutrition")
    edits_before = len(world.rec.sent(EditMessageText))
    await world.press(f"cl:{line_id}:p")
    sat_line = next(ln for ln in await world.lines(sat.id) if ln.direction_code == "nutrition")
    assert sat_line.kind == "weekly_planned" and sat_line.required  # в субботнем чек-листе есть неотвеченная прогулка
    redraw = world.rec.sent(EditMessageText)[edits_before + 1]  # [0] — исходное нажатое сообщение
    assert redraw.message_id == (await world.checklist(uid, date(2026, 12, 5))).message_id


# --- 10.4 смена режима, времени, пояса -----------------------------------------------------------

async def _set_profile(world, uid, **values):
    async with world.session_factory() as s:
        profile = await s.get(UserProfile, uid)
        for key, value in values.items():
            setattr(profile, key, value)
        await s.commit()


async def _reports(world, uid):
    return [c.report_date for c in await world.checklists(uid)]


async def test_mode_switch_evening_to_morning_loses_no_day(world):
    world.clock.set(msk(2026, 11, 11, 12, 0))
    uid = await create_user(world, mode=EVENING, checklist_time=time(21, 0), start_date=date(2026, 11, 11))
    await world.tick(msk(2026, 11, 11, 21, 0))
    assert await _reports(world, uid) == [date(2026, 11, 11)]
    await _set_profile(world, uid, checklist_mode=MORNING, checklist_time=time(8, 30))
    await world.tick(msk(2026, 11, 12, 8, 30))
    assert await _reports(world, uid) == [date(2026, 11, 11)]  # в чт утром ничего
    await world.tick(msk(2026, 11, 13, 8, 30))
    assert await _reports(world, uid) == [date(2026, 11, 11), date(2026, 11, 12)]  # в пт утром — за чт
    await world.tick(msk(2026, 11, 13, 9, 0))
    assert len(await _reports(world, uid)) == 2  # повторно не выдаётся
    assert [c.program_day_index for c in await world.checklists(uid)] == [1, 2]


async def test_mode_switch_morning_to_evening_loses_no_day(world):
    world.clock.set(msk(2026, 11, 10, 8, 0))
    uid = await create_user(world, mode=MORNING, checklist_time=time(8, 30), start_date=date(2026, 11, 9))
    await world.tick(msk(2026, 11, 10, 8, 30))
    await world.tick(msk(2026, 11, 11, 8, 30))
    assert await _reports(world, uid) == [date(2026, 11, 9), date(2026, 11, 10)]
    # в ср утром отмечен вт; переключаемся на вечер 20:00
    await _set_profile(world, uid, checklist_mode=EVENING, checklist_time=time(20, 0))
    await world.tick(msk(2026, 11, 11, 19, 59))
    assert len(await _reports(world, uid)) == 2
    await world.tick(msk(2026, 11, 11, 20, 0))
    assert await _reports(world, uid) == [date(2026, 11, 9), date(2026, 11, 10), date(2026, 11, 11)]
    new = await world.checklist(uid, date(2026, 11, 11))
    assert new.scheduled_for == msk(2026, 11, 11, 20, 0) and new.deadline_at == msk(2026, 11, 12, 12, 0)
    old = await world.checklist(uid, date(2026, 11, 10))
    assert old.mode == MORNING and old.deadline_at == msk(2026, 11, 12, 0, 0)  # выданный не изменился


async def test_time_change_after_delivery_waits_for_next_day(world):
    world.clock.set(msk(2026, 11, 11, 8, 0))
    uid = await create_user(world, checklist_time=time(9, 0), start_date=date(2026, 11, 10))
    await world.tick(msk(2026, 11, 11, 9, 0))
    assert await _reports(world, uid) == [date(2026, 11, 10)]
    await _set_profile(world, uid, checklist_time=time(8, 0))
    await world.tick(msk(2026, 11, 11, 10, 0))
    assert await _reports(world, uid) == [date(2026, 11, 10)]  # сегодня второго нет
    await world.tick(msk(2026, 11, 12, 8, 0))
    assert await _reports(world, uid) == [date(2026, 11, 10), date(2026, 11, 11)]
    assert (await world.checklist(uid, date(2026, 11, 11))).scheduled_for == msk(2026, 11, 12, 8, 0)


async def test_timezone_change_keeps_issued_checklist(world):
    world.clock.set(msk(2026, 11, 10, 8, 0))
    uid = await create_user(world, start_date=date(2026, 11, 9))
    await world.tick(msk(2026, 11, 10, 8, 30))
    first = await world.checklist(uid, date(2026, 11, 9))
    assert first.timezone == "Europe/Moscow" and first.deadline_at == msk(2026, 11, 11, 0, 0)
    await _set_profile(world, uid, timezone="Asia/Novosibirsk")
    # слот за 10-е в Новосибирске: 11 нояб 8:30 NSK = 11 нояб 04:30 МСК
    await world.tick(msk(2026, 11, 11, 4, 29))
    assert len(await _reports(world, uid)) == 1
    await world.tick(msk(2026, 11, 11, 4, 30))
    second = await world.checklist(uid, date(2026, 11, 10))
    assert second.timezone == "Asia/Novosibirsk"
    assert second.scheduled_for == msk(2026, 11, 11, 8, 30, tz="Asia/Novosibirsk")
    assert second.deadline_at == msk(2026, 11, 12, 0, 0, tz="Asia/Novosibirsk")
    first = await world.checklist(uid, date(2026, 11, 9))
    assert first.timezone == "Europe/Moscow" and first.deadline_at == msk(2026, 11, 11, 0, 0)


# --- 10.5 неделя без отметок ----------------------------------------------------------------------

async def test_week_without_answers_missed_and_counters(world):
    uid = await _setup(world)
    msg_ids = {}
    for i in range(8):
        report = START + timedelta(days=i)
        cl = await _issue(world, report, uid)
        msg_ids[report] = cl.message_id
        if report == START:  # день 1: отмечена только овощи
            await world.press(f"cl:{await _line_id(world, uid, report, 'nutrition')}:d", message_id=cl.message_id)
    await world.tick(msk(2026, 12, 9, 0, 0))  # после дедлайна восьмого и всех предыдущих
    checklists = await world.checklists(uid)
    assert [c.program_day_index for c in checklists] == list(range(1, 9))
    assert [(c.program_week, c.week_day) for c in checklists] == [(1, d) for d in range(1, 8)] + [(2, 1)]
    assert all(c.closed_at is not None for c in checklists)
    first = await _answers(world, uid, START)
    assert first == {"nutrition": "done", "sleep": "missed", "activity": "missed"}
    assert set((await _answers(world, uid, date(2026, 12, 3))).values()) == {"missed"}
    system_lines = [ln for c in checklists for ln in await world.lines(c.id) if ln.answer == "missed"]
    assert all(ln.answered_by == "system" for ln in system_lines)
    first_cl = checklists[0]
    assert next(ln for ln in await world.lines(first_cl.id) if ln.answer == "missed").answered_at == first_cl.deadline_at
    async with world.session_factory() as s:
        counts = await week_done_counts(s, uid, 1)
        assert sum(counts.values()) == 1  # missed не считаются
    closed_events = await _events(world, "checklist_closed")
    assert len(closed_events) == 8 and closed_events[0].payload == {"missed": 2, "completed": False}
    # сообщение закрыто: последнее редактирование первого чек-листа без кнопок и с подписью
    edit = [e for e in world.rec.sent(EditMessageText) if e.message_id == msg_ids[START]][-1]
    assert "Срок отметки прошёл" in edit.text and edit.reply_markup is None
    assert "не отмечено" in edit.text and "1 из 6" in edit.text


# --- 10.6 callback-и ------------------------------------------------------------------------------

async def _three_lines(world):
    uid = await _setup(world)
    cl = await _issue(world, START, uid)
    lines = await world.lines(cl.id)
    return uid, cl, lines


def _answer_texts(world):
    return [c.text for c in world.rec.sent(AnswerCallbackQuery)]


async def test_repeat_callback_changes_nothing_and_summary_once(world):
    uid, cl, lines = await _three_lines(world)
    veg, sleep, walk = (ln.id for ln in lines)
    await world.press(f"cl:{veg}:d", message_id=cl.message_id)
    await world.press(f"cl:{veg}:n", message_id=cl.message_id)  # другое значение той же строки
    assert _answer_texts(world)[-1] == "Уже отмечено"
    assert (await _answers(world, uid, START))["nutrition"] == "done"
    assert len(await _events(world, "line_answered")) == 1
    await world.press(f"cl:{sleep}:n", message_id=cl.message_id)
    assert not any("Итог дня" in m.text for m in world.sends())
    await world.press(f"cl:{walk}:d", message_id=cl.message_id)
    summaries = [m for m in world.sends() if "Итог дня" in m.text]
    assert len(summaries) == 1
    assert "сделано 2 из 3" in summaries[0].text and "Питание: 1 из 6 на неделе" in summaries[0].text
    await world.press(f"cl:{walk}:d", message_id=cl.message_id)
    assert len([m for m in world.sends() if "Итог дня" in m.text]) == 1
    done = await world.checklist(uid, START)
    assert done.completed_at is not None and done.summary_state == "sent" and done.summary_sent_at is not None
    assert len(await _events(world, "checklist_completed")) == 1
    # исходное сообщение редактируется, после ответа у строки нет кнопок
    last_edit = world.rec.sent(EditMessageText)[-1]
    assert last_edit.message_id == cl.message_id and _callbacks(last_edit) == ["mc:1"]
    assert "1 из 6 ✅" in last_edit.text and "➖ не сегодня" in last_edit.text


async def test_parallel_callbacks_single_answer_and_summary(world):
    uid = await _setup(world, {"nutrition.vegetables": {}})
    cl = await _issue(world, START, uid)
    (line,) = await world.lines(cl.id)
    await asyncio.gather(*(world.press(f"cl:{line.id}:d", message_id=cl.message_id) for _ in range(4)))
    assert len(await _events(world, "line_answered")) == 1
    assert len(await _events(world, "checklist_completed")) == 1
    assert len([m for m in world.sends() if "Итог дня" in m.text]) == 1
    assert _answer_texts(world).count("Уже отмечено") == 3


async def test_late_callback_rejected_at_deadline_boundaries(world):
    uid = await _setup(world, {"nutrition.vegetables": {}, "activity.walk_20": {}})
    cl = await _issue(world, START, uid)
    veg, walk = (ln.id for ln in await world.lines(cl.id))
    # утренний режим: дедлайн (R+2) 00:00 — 2 декабря 00:00 для R=30 нояб
    world.clock.set(msk(2026, 12, 1, 23, 59, 59))
    await world.press(f"cl:{veg}:d", message_id=cl.message_id)
    assert (await _answers(world, uid, START))["nutrition"] == "done"
    world.clock.set(msk(2026, 12, 2, 0, 0, 0))
    await world.press(f"cl:{walk}:d", message_id=cl.message_id)
    assert _answer_texts(world)[-1] == "Срок отметки уже прошёл"
    assert (await _answers(world, uid, START))["activity"] is None  # tick ещё не закрывал: ничего не изменено
    last_edit = world.rec.sent(EditMessageText)[-1]
    assert last_edit.reply_markup is None and "Срок отметки прошёл" in last_edit.text
    assert not any("Итог дня" in m.text for m in world.sends())


async def test_evening_deadline_boundary(world):
    world.clock.set(msk(2026, 11, 11, 12, 0))
    uid = await create_user(world, mode=EVENING, checklist_time=time(21, 0),
                            levels={"nutrition.vegetables": {}, "activity.walk_20": {}}, start_date=date(2026, 11, 11))
    await world.tick(msk(2026, 11, 11, 21, 0))
    cl = await world.checklist(uid, date(2026, 11, 11))
    veg, walk = (ln.id for ln in await world.lines(cl.id))
    async with world.session_factory() as s:
        now_ok = msk(2026, 11, 12, 11, 59, 59)
        assert (await mark_line(s, user_id=uid, line_id=veg, action="d", now=now_ok)).status == "ok"
        late = await mark_line(s, user_id=uid, line_id=walk, action="d", now=msk(2026, 11, 12, 12, 0, 0))
        assert late.status == "expired"
        await s.commit()


async def test_foreign_callback_is_rejected(world):
    uid, cl, lines = await _three_lines(world)
    await world.press(f"cl:{lines[0].id}:d", telegram_id=888, message_id=cl.message_id)
    assert (await _answers(world, uid, START))["nutrition"] is None
    assert not world.rec.sent(EditMessageText)
    assert await _events(world, "line_answered") == []
    # неизвестная строка и неподходящее действие тоже отклоняются
    await world.press("cl:99999:d")
    await world.press(f"cl:{lines[0].id}:p", message_id=cl.message_id)  # «перенести» — только недельным
    assert (await _answers(world, uid, START))["nutrition"] is None


async def test_callback_after_manual_close_does_not_change(world):
    uid, cl, lines = await _three_lines(world)
    await world.tick(msk(2026, 12, 2, 0, 0))
    await world.press(f"cl:{lines[0].id}:d", message_id=cl.message_id)
    assert (await _answers(world, uid, START))["nutrition"] == "missed"
    assert _answer_texts(world)[-1] == "Срок отметки уже прошёл"


async def test_message_shape(world):
    uid, cl, lines = await _three_lines(world)
    msg = world.sends()[0]
    head, *rest = msg.text.split("\n")
    assert head == "<b>Чек-лист за вчера · пн, 30 ноября</b>"
    assert "🥦 Питание · Овощи: 2–3 порции в день (порция — с кулак) · 0 из 6 на неделе" in msg.text
    assert "😴 Сон · Сегодня утром: подъём в окне 7:00–9:00 · 0 из 6 на неделе" in msg.text
    assert "🚶 Активность · Прогулка 20 минут" in msg.text
    assert [b.text for row in msg.reply_markup.inline_keyboard for b in row] == [
        "🥦 ✅ Сделано", "🥦 ➖ Не сегодня", "😴 ✅ Сделано", "😴 ➖ Не сегодня", "🚶 ✅ Сделано", "🚶 ➖ Не сегодня", "🎯 Мини-челлендж выполнен · +50"]
    assert len(msg.reply_markup.inline_keyboard) == 4
    assert msg.chat_id == 777 and cl.message_id is not None
    sleep_line = lines[1]
    assert sleep_line.night_ending_on == date(2026, 12, 1)  # утро, которым кончается ночь


async def test_reopen_via_command_menu_button_and_none_open(world):
    uid, cl, lines = await _three_lines(world)
    await world.press(f"cl:{lines[0].id}:d", message_id=cl.message_id)
    before = len(world.sends())
    await world.command("/checklist")
    assert len(world.sends()) == before + 1
    reopened = world.sends()[-1]
    assert "1 из 6 ✅" in reopened.text and len(reopened.reply_markup.inline_keyboard) == 3
    new_id = (await world.checklist(uid, START)).message_id
    assert new_id != cl.message_id  # message_id обновился
    # кнопка меню
    await world.dp.feed_update(world.bot, text_update("📋 Чек-лист", tg_user()))
    assert len(world.sends()) == before + 2
    # после дедлайна открытых нет
    world.clock.set(msk(2026, 12, 2, 0, 0))
    await world.tick()
    await world.command("/checklist")
    assert "Открытых чек-листов сейчас нет" in world.sends()[-1].text
    assert "за вт, 1 декабря" in world.sends()[-1].text


async def test_reminder_button_reopens_one_checklist(world):
    uid, cl, lines = await _three_lines(world)
    before = len(world.sends())
    await world.press(f"cl:open:{cl.id}")
    assert len(world.sends()) == before + 1
    await world.press(f"cl:open:{cl.id}", telegram_id=888)  # чужой — молча
    assert len(world.sends()) == before + 1
