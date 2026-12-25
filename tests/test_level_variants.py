"""Варианты выдаются из каталога и остаются частью снимка на всём пути задания."""

from datetime import time, timedelta

import pytest
from sqlalchemy import select

from natrium.models import Assignment, BotOutbox, HabitCheck, Level, UserProfile
from natrium.services import assignments as asg, progression as prog
from natrium.services.catalog_admin import ValidationFailed
from natrium.services.checklists import mark_line
from natrium.services.level_variants import VARIANT_OPTIONS
from natrium.services.schedule import MORNING
from tests.factories import assignments_of, complete_card, create_user, db_all, outbox_of, slot_of
from tests.test_admin_catalog import edit_level, get_level
from tests.factories import HABITS, authorization, habit_client, open_page
from tests.test_progression import answer, offers, one_dw, play, setup, week_start



def alternative(title="Движение в обед", **overrides):
    return {
        "alt_enabled": "1",
        "alt_title": title,
        "alt_task_text": "Двигаться во время обеденного перерыва.",
        "alt_checklist_template": "Движение во время обеденного перерыва",
        "alt_why_text": "Удобно начать с короткого перерыва.",
        "alt_plan_b_text": "Пять минут движения",
        "alt_cadence": "weekly",
        "alt_report_scope": "day",
        "alt_target_per_week": "2",
        "alt_plan_b_target_per_week": "1",
        **overrides,
    }


async def complete_typed_week(world, uid):
    issued = []
    for weekday in range(7):
        report = week_start(1) + timedelta(days=weekday)
        await world.tick(slot_of(report, MORNING, time(8, 30)))
        checklist = await world.checklist(uid, report)
        assert checklist is not None
        issued.append(checklist)
        if weekday < 3:
            (line,) = await world.lines(checklist.id)
            async with world.session_factory() as s:
                result = await mark_line(
                    s, user_id=uid, line_id=line.id, action="d", now=world.clock.now(),
                    workout_type=("strength", "strength", "other")[weekday],
                )
                assert result.status == "ok"
                await s.commit()
    await world.tick(issued[-1].deadline_at)


async def open_variant_card(world, client, checkpoint, assignment, next_week, telegram_id):
    # Ночной дедлайн закрывает неделю, а чек-поинт уходит утром до чек-листа за следующий отчётный день.
    morning = slot_of(week_start(next_week), MORNING, time(8))
    assert checkpoint.user_id == assignment.user_id and checkpoint.chat_id == telegram_id
    assert checkpoint.state == "pending" and world.clock.now() < checkpoint.not_before == morning
    await world.tick(morning)
    (sent,) = await db_all(world, BotOutbox, BotOutbox.id == checkpoint.id)
    assert sent.state == "sent"
    message = next(msg for msg in world.rec.screen() if msg.id == sent.message_id)
    assert message.reply_markup.inline_keyboard[0][0].web_app is not None
    headers = authorization(telegram_id, world.clock.now())
    return await open_page(client, headers, "tasks", f"setup:{assignment.id}")


def variant_action(card, branch):
    prefix = "Основное задание" if branch == "main" else "Альтернативное задание"
    [token] = [action["action"] for option in card["cards"] if prefix in option.get("title", "")
               for action in option["actions"] if action["label"] == "Выбрать"]
    return token


@pytest.mark.parametrize("branch", ["main", "alternative"])
async def test_level_six_to_maintenance_with_variant(world, branch, tmp_path, monkeypatch):
    level6, level7, level8 = "activity.strength_twice", "activity.walk_60", "activity.walk_75"
    # У ранее выданного уровня 6 был обязательный состав 2+1.
    async with world.session_factory.begin() as s:
        old = await s.scalar(select(Level).where(Level.key == level6))
        old.key = "activity.three_activities"
        old.title = "3 активности в неделю"
        old.target_per_week = 3
        old.min_start_per_week = None
        old.plan_b_target_per_week = 2
        old.rules = {"composition": [
            {"kind": "strength", "count": 2, "label": "Силовая"},
            {"kind": "other", "count": 1, "label": "Новая или любимая активность"},
        ]}
    level6 = "activity.three_activities"
    uid = await setup(world, {level6: {"days": [0, 1, 2], "already_doing": True}})
    foreign_uid = await create_user(world, telegram_id=778, levels={})
    (first,) = await assignments_of(world, uid, "active")
    assert first.target_per_week == 3
    assert first.level_snapshot["composition_version"] == 1
    edited = await edit_level(world, level6, title="Новое название состава")
    assert edited.assignments_updated == 1  # версия состава та же: название догоняет каталог
    (first,) = await assignments_of(world, uid, "active")
    assert first.level_snapshot["title"] == "Новое название состава"

    await edit_level(world, level7, **alternative(alt_target_choices="2, 3"))
    await edit_level(
        world, level8, **alternative(
            "Короткое движение вечером", alt_cadence="daily", alt_target_per_week="4",
            alt_min_start_per_week="2",
        ),
    )
    await complete_typed_week(world, uid)
    assert (await one_dw(world, uid, 1, "activity")).outcome == "checkpoint"
    checkpoint = (await outbox_of(world, "checkpoint"))[-1]
    assert first.level_snapshot["title"] in checkpoint.body and "Движение в обед" in checkpoint.body

    (pending,) = await assignments_of(world, uid, "setup")
    assert pending.setup_step == "variant" and pending.target_per_week is None
    await edit_level(world, level7, title="Другой основной текст", **alternative("Новая обеденная версия"))
    # Выбор ещё не сделан: карточка пересобирается по новому каталогу.
    (pending,) = await assignments_of(world, uid, "setup")
    assert pending.setup_step == "variant"
    assert pending.level_snapshot[VARIANT_OPTIONS]["main"]["title"] == "Другой основной текст"
    assert pending.level_snapshot[VARIANT_OPTIONS]["alternative"]["title"] == "Новая обеденная версия"
    original_options = pending.level_snapshot[VARIANT_OPTIONS]
    level = await get_level(world, level7)
    # Position is server-owned: variant editing cannot reorder the catalogue.
    assert level.position == (await get_level(world, level7)).position

    async with habit_client(world, tmp_path, monkeypatch) as client:
        card = await open_variant_card(world, client, checkpoint, pending, next_week=2, telegram_id=777)
        assert "Новая обеденная версия" in str(card) and "Движение в обед" not in str(card)
        choice = {"action": variant_action(card, branch)}
        foreign = authorization(778, world.clock.now())
        owner = authorization(777, world.clock.now())
        assert (await client.post(HABITS, headers=foreign, json=choice)).status_code == 409
        invalid = {"action": choice["action"] + "invalid"}
        assert (await client.post(HABITS, headers=owner, json=invalid)).status_code == 409
        (still_pending,) = await assignments_of(world, uid, "setup")
        assert still_pending.level_snapshot == pending.level_snapshot
        assert not still_pending.already_doing
        assert await assignments_of(world, foreign_uid) == []

        assert (await client.post(HABITS, headers=owner, json=choice)).status_code == 200
        other = "main" if branch == "alternative" else "alternative"
        assert (await client.post(HABITS, headers=owner, json={"action": variant_action(card, other)})).status_code == 409
        assert (await client.post(HABITS, headers=owner, json=choice)).status_code == 409
    (chosen,) = await assignments_of(world, uid, "setup")
    assert chosen.level_snapshot == {**original_options[branch], "variant_key": branch}
    assert chosen.setup_step == "frequency"
    if branch == "alternative":
        assert asg.level_track(chosen.level_snapshot) != asg.level_track(original_options["main"])
        assert chosen.level_snapshot["prep_step_text"] is None
    await complete_card(world, pending.id, already_doing=True)
    await world.tick(slot_of(week_start(2), MORNING, time(8, 30)))
    edit = await edit_level(world, level7, title="Правка в текущей неделе", **alternative("Новая карточка"))
    assert edit.assignments_updated == 1
    issued = await play(world, uid, 2, {"activity": original_options[branch]["target_per_week"]})
    (first_line,) = await world.lines(issued[0].id)
    assert asg.render_line_text(chosen.level_snapshot, chosen.params) in first_line.text
    row = await one_dw(world, uid, 2, "activity")
    assert (row.level_key, row.accelerated, row.outcome) == (level7, True, "checkpoint")

    (pending8,) = await assignments_of(world, uid, "setup")
    branch8 = pending8.level_snapshot[VARIANT_OPTIONS][branch]
    assert branch8["cadence"] == "daily"
    checkpoint8 = (await outbox_of(world, "checkpoint"))[-1]
    async with habit_client(world, tmp_path, monkeypatch) as client:
        card8 = await open_variant_card(world, client, checkpoint8, pending8, next_week=3, telegram_id=777)
        owner = authorization(777, world.clock.now())
        assert (await client.post(HABITS, headers=owner, json={"action": variant_action(card8, branch)})).status_code == 200
    await complete_card(world, pending8.id, already_doing=True)
    await play(world, uid, 3, {"activity": branch8["target_per_week"]})
    row = await one_dw(world, uid, 3, "activity")
    assert (row.level_key, row.accelerated, row.outcome) == (level8, True, "checkpoint")
    (pending9,) = await assignments_of(world, uid, "setup")
    assert pending9.level_snapshot["key"] == "activity.combined_training"
    assert pending9.level_snapshot["composition_version"] == 2
    await complete_card(world, pending9.id, already_doing=True, frequency=4)
    await play(world, uid, 4, {"activity": 4}, workout_types=("strength", "strength", "other", "other"))
    row = await one_dw(world, uid, 4, "activity")
    assert (row.level_key, row.accelerated, row.outcome) == ("activity.combined_training", True, "checkpoint")
    assert await assignments_of(world, uid, "setup") == []
    final = (await outbox_of(world, "checkpoint"))[-1]
    assert pending9.level_snapshot["title"] in final.body and "поддержания" in final.body

    await edit_level(world, level8, alt_enabled="0", title="Название после отключения выбора")
    await play(world, uid, 5, {})
    await play(world, uid, 6, {})
    assert await assignments_of(world, uid, "active") == []
    (habit,) = await db_all(world, Assignment, Assignment.id == pending8.id)
    # основная ветка догоняет название и в пройденном задании; отключённой альтернативе догонять нечего
    renamed = {"title": "Название после отключения выбора"} if branch == "main" else {}
    assert habit.level_snapshot == {**branch8, **renamed, "variant_key": branch}
    assert (habit.status, habit.close_reason) == ("closed", "consolidated")
    checks = await db_all(world, HabitCheck, HabitCheck.assignment_id == habit.id, order=HabitCheck.program_week)
    assert len(checks) >= 2
    async with world.session_factory() as s:
        for check in checks[-2:]:
            await prog.answer_habit_check(s, uid, check.id, "n", world.clock.now())
        await s.commit()
    (offer,) = [o for o in await offers(world, uid, "habit_slipping") if o.assignment_id == habit.id]
    result = await answer(world, uid, offer.id, "return")
    assert result.status == "ok"
    (returned,) = await assignments_of(world, uid, "scheduled", "active")
    assert returned.return_of_assignment_id == habit.id
    assert returned.level_snapshot == habit.level_snapshot
    assert returned.target_per_week == habit.target_per_week
    assert returned.planned_weekdays == habit.planned_weekdays


async def test_sleep_alternative_has_its_own_scope_and_does_not_inherit_bedtime(world):
    uid = await setup(world, {})
    level_key = "sleep.consistent_schedule"
    async with world.session_factory() as s:
        profile = await s.get(UserProfile, uid)
        profile.bedtime = time(23)
        await s.commit()
    await edit_level(world, level_key, **alternative(
        "Проверка за ночь", alt_cadence="daily", alt_report_scope="night",
        alt_target_per_week="4", alt_min_start_per_week="2",
    ))
    async with world.session_factory() as s:
        level = await s.scalar(select(Level).where(Level.key == level_key))
        a = await asg.create_setup_assignment(s, uid, level)
        assert a.level_snapshot[VARIANT_OPTIONS]["main"]["required_params"]
        await asg.choose_variant(s, a, "alternative")
        assert a.level_snapshot["report_scope"] == "night"
        assert a.level_snapshot["required_params"] == []
        assert "bedtime_tolerance_minutes" not in a.level_snapshot["rules"]
        assert a.params == {}
        assert asg.frequency_options(a) == [2, 3, 4]
        await asg.choose_frequency(s, a, 3)
        assert asg.week_target(a) == 3
        a.plan_b = True
        assert asg.week_target(a) == 1
        assert "Пять минут движения" in asg.render_line_text(a.level_snapshot, a.params, plan_b=True)
