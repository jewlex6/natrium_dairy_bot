"""Фаза 2 этапа 03: правки по ревью (ускорение между неделями, строки в заполненном чек-листе,
окно между дедлайном и тиком, «Уже делаю это» на недельных уровнях)."""

from datetime import date, time, timedelta

from sqlalchemy import select

from natrium.models import Assignment, Level, UserProfile
from natrium.services import assignments as asg
from natrium.services import progression as prog
from natrium.services.schedule import EVENING
from tests.factories import (
    assert_single_active,
    assignments_of,
    create_user,
    events_of,
    mark,
    msk,
    play_week,
    slot_of,
)
from tests.factories import HABITS, actions, authorization, habit_client, open_page, submit
from tests.test_progression import START, WALK, one_dw, play, setup, week_start


# --- A1: ускорение, снятое после выдачи первого чек-листа следующей недели ------------------------------------

async def test_accelerated_flag_dropped_at_week_close_applies_to_already_issued_next_week(world):
    uid = await setup(world, {"activity.walk_20": {"already_doing": True}})
    await play(world, uid, 1, {"activity": 4}, close=False)  # ускоренная неделя 1 неуспешна (4 из 6)
    async with world.session_factory() as s:
        profile = await s.get(UserProfile, uid)
        profile.checklist_mode, profile.checklist_time = EVENING, time(20, 0)
        await s.commit()
    world.clock.set(msk(2026, 12, 7, 9, 0))
    await world.tick(msk(2026, 12, 7, 20, 0))  # первый чек-лист недели 2 выдан ДО закрытия недели 1
    assert [c.program_week for c in await world.checklists(uid)][-1] == 2
    assert (await one_dw(world, uid, 2, "activity")).accelerated is True  # условия захвачены с ускорением
    await world.tick(msk(2026, 12, 8, 0, 0))  # дедлайн дня 7 недели 1
    assert (await one_dw(world, uid, 1, "activity")).outcome == "accelerated_failed"
    (a,) = await assignments_of(world, uid, "active")
    assert not a.accelerated

    await play_week(world, uid, week_start(2), {"activity": 6}, mode=EVENING, at=time(20, 0))
    row = await one_dw(world, uid, 2, "activity")
    assert (row.success, row.streak, row.outcome, row.accelerated) == (True, 1, "success", False)
    (a,) = await assignments_of(world, uid, "active")
    assert a.checkpoint_week is None and await assignments_of(world, uid, "setup") == []
    await assert_single_active(world, uid)


# --- A2: строка в уже заполненном чек-листе необязательна ----------------------------------------------------------

async def test_line_added_to_completed_checklist_is_optional(world):
    uid = await setup(world, {"nutrition.vegetables": {}, "activity.strength_mini": {"days": [0, 1]}})
    for report in (date(2026, 11, 30), date(2026, 12, 1)):
        await world.tick(slot_of(report, "morning", time(8, 30)))
        cl = await world.checklist(uid, report)
        for line in await world.lines(cl.id):
            await mark(world, uid, line.id, "e" if line.kind == "weekly_offplan" else "d", world.clock.now())
    await world.tick(slot_of(date(2026, 12, 2), "morning", time(8, 30)))
    day3 = await world.checklist(uid, date(2026, 12, 2))
    assert [ln.direction_code for ln in await world.lines(day3.id)] == ["nutrition"]  # цель недели выполнена
    for line in await world.lines(day3.id):
        await mark(world, uid, line.id, "d", world.clock.now())
    assert (await world.checklist(uid, date(2026, 12, 2))).completed_at is not None
    async with world.session_factory() as s:  # человек добавил субботу в план: строка вернулась бы в эту дату
        a = await s.scalar(select(Assignment).where(Assignment.direction_code == "activity"))
        a.personal_per_week, a.planned_weekdays = 3, [0, 1, 2]
        redraw = await prog.sync_direction_lines(s, uid, 1, "activity", world.clock.now())
        await s.commit()
    assert redraw == [day3.id]
    lines = await world.lines(day3.id)
    added = next(ln for ln in lines if ln.direction_code == "activity")
    assert added.kind == "weekly_planned" and added.required is False
    assert (await world.checklist(uid, date(2026, 12, 2))).completed_at is not None


# --- A3: окно между дедлайном и тиком планировщика --------------------------------------------------------------------

async def test_effective_week_with_now_treats_passed_deadline_as_final_and_sync_skips_such_lines(world):
    uid = await setup(world, WALK)
    await world.tick(slot_of(START, "morning", time(8, 30)))
    (cl,) = await world.checklists(uid)
    inside, after = cl.deadline_at - timedelta(minutes=1), cl.deadline_at + timedelta(minutes=1)
    async with world.session_factory() as s:
        assert (await prog.effective_week(s, uid)).started  # без now — только closed_at
        assert (await prog.effective_week(s, uid, inside)).started
        eff = await prog.effective_week(s, uid, after)
        assert (eff.week, eff.latest, eff.started) == (2, 1, False)
    # строки чек-листа с прошедшим дедлайном (тик ещё не закрыл его) не трогаем
    async with world.session_factory() as s:
        a = (await s.scalars(select(Assignment).where(Assignment.status == "active"))).one()
        a.plan_b = True
        assert await prog.sync_direction_lines(s, uid, 1, "activity", after) == []
        await s.commit()
    (line,) = await world.lines(cl.id)
    assert "План Б" not in line.text
    # и решение пользователя в этом окне уходит на следующую неделю
    world.clock.set(after)
    async with world.session_factory() as s:
        card = await s.scalar(select(Assignment).where(Assignment.status == "active"))
        card.plan_b = False
        await s.commit()
    from natrium.models import ProgressOffer

    async with world.session_factory() as s:
        offer = ProgressOffer(user_id=uid, assignment_id=card.id, direction_code="activity", kind="low_performance",
                              source_week=1, options=["plan_b", "keep"], status="open")
        s.add(offer)
        await s.commit()
        offer_id = offer.id
    async with world.session_factory() as s:
        result = await prog.answer_offer(s, uid, offer_id, "plan_b", after)
        await s.commit()
    assert result.redraw_checklist_ids == [] and "со следующей недели" in result.settle_text
    (a,) = await assignments_of(world, uid, "active")
    assert not a.plan_b and a.pending_terms == {"plan_b": True, "from_week": 2}


# --- A4: «Уже делаю это» на недельном уровне -----------------------------------------------------------------------------

async def _weekly_setup(world, uid, key="activity.strength_mini"):
    async with world.session_factory() as s:
        level = await s.scalar(select(Level).where(Level.key == key))
        a = await asg.create_setup_assignment(s, uid, level)
        await s.commit()
        return a.id


async def test_already_doing_available_on_days_step_of_weekly_level_service(world):
    uid = await setup(world, {})
    aid = await _weekly_setup(world, uid)
    async with world.session_factory() as s:
        a = await asg.get_owned_setup(s, uid, aid)
        assert a.setup_step == "days" and not a.already_doing
        await asg.mark_already_doing(s, a)
        await asg.mark_already_doing(s, a)  # повтор безопасен
        assert a.already_doing and a.setup_step == "days"
        await asg.toggle_day(s, a, 1)
        await asg.toggle_day(s, a, 4)
        await asg.confirm_days(s, a)
        assert a.setup_step != "days"
        try:
            await asg.mark_already_doing(s, a)
        except asg.AssignmentError as exc:
            assert exc.code == "wrong_step"
        else:
            raise AssertionError("после дней флаг ставить нельзя")
        await s.commit()


async def test_already_doing_button_on_weekly_card_in_onboarding_flow(world, tmp_path, monkeypatch):
    """Недельный уровень в онбординге: кнопка на шаге дней, после нажатия — отметка, шаг не меняется."""
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, levels={"nutrition.vegetables": {}, "sleep.wake_window_2h": {}},
                            onboarded=False, access_days=300)
    async with world.session_factory() as s:
        profile = await s.get(UserProfile, uid)
        profile.onboarding_step = "tasks"
        await s.commit()
    async with world.session_factory() as s:  # каталог правили в админке: у первого уровня активности — недельный ритм
        walk = await s.scalar(select(Level).where(Level.key == "activity.walk_20"))
        walk.cadence, walk.target_per_week, walk.min_start_per_week, walk.target_choices = "weekly", 2, None, None
        await s.commit()
    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await open_page(client, headers, "onboarding")
        data = await submit(client, headers, data, label="Настроить задание")
        [already] = [action for action in actions(data) if action["label"] == "Уже делаю это"]
        data = await submit(client, headers, data, label="Уже делаю это")
        replay = await client.post(HABITS, headers=headers, json={"action": already["action"]})
        assert replay.status_code == 409
        (a,) = await assignments_of(world, uid, "setup", direction="activity")
        assert a.already_doing and a.setup_step == "days"
        for day in ("Вт", "Пт"):
            data = await submit(client, headers, data, label=day)
        data = await submit(client, headers, data, label="Подтвердить дни")
        await submit(client, headers, data, label="Пропустить")
    (a,) = await assignments_of(world, uid, "active", direction="activity")
    assert a.accelerated and a.already_doing
    assert (await events_of(world, "already_doing"))[0].assignment_id == a.id


# --- D: экранирование пользовательского ввода и каталога в сообщениях прогрессии -----------------------------------------

async def test_progress_messages_escape_user_goal_and_catalog_text(world):
    from natrium.models import Direction
    from natrium.services.progression_messages import render_checkpoint, render_offer, render_tips

    uid = await setup(world, WALK)
    async with world.session_factory() as s:
        (a,) = await assignments_of(world, uid, "active")
        a = await s.get(Assignment, a.id)
        a.level_snapshot = {**a.level_snapshot, "title": "<b>Ходьба</b> & бег", "why_text": "<script>x</script>",
                            "plan_b_text": "<i>легче</i>", "task_text": "<u>задание</u>"}
        direction = await s.get(Direction, "activity")
        body, _ = await render_checkpoint(
            s, a, direction, next_snap=a.level_snapshot, setup_id=1, goal="<a href='x'>похудеть</a> & жить")
        assert "<a href" not in body and "&lt;a href=" in body and "&lt;b&gt;Ходьба&lt;/b&gt; &amp; бег" in body
        tips = await render_tips(s, a, direction)
        assert "<script>" not in tips and "&lt;script&gt;" in tips
        from natrium.models import ProgressOffer

        offer = ProgressOffer(user_id=uid, assignment_id=a.id, direction_code="activity", kind="low_performance",
                              source_week=1, options=["plan_b", "keep"], status="open")
        offer_body, _ = await render_offer(s, offer, a, direction)
        assert "<i>легче</i>" not in offer_body and "&lt;i&gt;легче&lt;/i&gt;" in offer_body
