"""Сервис назначений и журнал событий (то, что фаза B подключает к онбордингу)."""

from datetime import time

import pytest
from sqlalchemy import select

from natrium.models import Level, UserEvent, UserProfile
from natrium.services import assignments as asg
from natrium.services.events import record_event
from tests.factories import create_user, msk


async def _level(session, key):
    return await session.scalar(select(Level).where(Level.key == key))


async def _kinds(session):
    return [e.kind for e in (await session.scalars(select(UserEvent).order_by(UserEvent.id))).all()]


async def test_daily_card_flow_with_wake_window_and_prep(world):
    uid = await create_user(world, levels={}, onboarded=False)
    now = msk(2026, 12, 1, 9, 0)
    async with world.session_factory() as s:
        a = await asg.create_setup_assignment(s, uid, await _level(s, "sleep.wake_window_2h"))
        assert a.setup_step == "frequency" and asg.frequency_options(a) == [3, 4, 5, 6]
        assert a.planned_weekdays == []  # дни человек отмечает сам
        again = await asg.create_setup_assignment(s, uid, await _level(s, "sleep.wake_window_2h"))
        assert again.id == a.id  # повтор карточки не плодит назначения
        with pytest.raises(asg.AssignmentError):
            await asg.choose_frequency(s, a, 2)
        await asg.choose_frequency(s, a, 4)
        assert a.personal_per_week == 4 and a.setup_step == "days"
        with pytest.raises(asg.AssignmentError) as err:  # нельзя активировать до конца настройки
            await asg.activate_assignment(s, a, now=now)
        assert err.value.code == "wrong_step"
        with pytest.raises(asg.AssignmentError) as too_few:  # без выбранных дней «Готово» не проходит
            await asg.confirm_days(s, a)
        assert too_few.value.code == "too_few"
        for day in (0, 1, 2, 3):
            await asg.toggle_day(s, a, day)  # пн–чт
        await asg.confirm_days(s, a)
        assert a.setup_step == "params"
        await asg.set_param(s, a, "wake_window_start", time(7, 0))
        assert a.params == {"wake_window_start": "07:00"} and a.setup_step == "prep"
        profile = await s.get(UserProfile, uid)
        assert profile.wake_window_start == time(7, 0)
        await asg.answer_prep_step(s, a, done=True, now=now)
        assert a.prep_step_done_at == now and a.setup_step == "done"
        assert await asg.finish_if_ready(s, a, now=now) and a.status == "active"
        assert await _kinds(s) == ["prep_step_done", "assignment_activated"]
        assert asg.render_line_text(a.level_snapshot, a.params) == "Сегодня утром: подъём в окне 7:00–9:00"


async def test_days_validation_daily_and_weekly(world):
    uid = await create_user(world, levels={}, onboarded=False)
    async with world.session_factory() as s:
        a = await asg.create_setup_assignment(s, uid, await _level(s, "nutrition.vegetables"))
        await asg.choose_frequency(s, a, 5)
        for day in (2, 3):
            await asg.toggle_day(s, a, day)
        assert asg.days_error(a) == "too_few"  # выбрано 2 дня при частоте 5
        with pytest.raises(asg.AssignmentError):
            await asg.confirm_days(s, a)

        w = await asg.create_setup_assignment(s, uid, await _level(s, "activity.strength_twice"))
        await asg.choose_frequency(s, w, 2)
        assert w.setup_step == "days" and w.target_per_week == 2 and w.planned_weekdays == []
        await asg.toggle_day(s, w, 1)
        assert asg.days_error(w) == "not_exact"
        await asg.toggle_day(s, w, 4)
        await asg.confirm_days(s, w)
        assert w.setup_step == "params" or w.setup_step in ("prep", "done")

        with pytest.raises(asg.AssignmentError):
            await asg.toggle_day(s, a, 9)


async def test_already_doing_and_workdays_default(world):
    uid = await create_user(world, levels={}, onboarded=False)
    now = msk(2026, 12, 1, 9, 0)
    async with world.session_factory() as s:
        # Историческая карточка с рабочими днями, удалённая из нового каталога.
        level = await _level(s, "activity.walk_45")
        level.key = "activity.sitting_breaks"
        level.target_per_week = 4
        level.min_start_per_week = 2
        level.day_mode = "workdays"
        level.rules = {"default_days": [0, 1, 2, 3, 4], "break_minutes": "2–3"}
        a = await asg.create_setup_assignment(s, uid, level)
        assert a.planned_weekdays == []  # rules.default_days — подсказка каталога, не предвыбор и не запрет
        await asg.mark_already_doing(s, a)
        assert a.already_doing and a.personal_per_week == 4 and a.setup_step == "days"
        for day in (0, 1, 2, 3, 6):  # выходной тоже допустим
            await asg.toggle_day(s, a, day)
        await asg.confirm_days(s, a)
        while a.setup_step != "done":
            if a.setup_step == "prep":
                await asg.answer_prep_step(s, a, done=False, now=now)
        await asg.activate_assignment(s, a, now=now)
        assert await _kinds(s) == ["assignment_activated", "already_doing"]  # «Пропустить» — без prep_step_done

        shop = await asg.create_setup_assignment(s, uid, await _level(s, "nutrition.meal_prep"))
        await asg.mark_already_doing(s, shop)
        assert shop.setup_step == "frequency"  # цель 1 или 2 всё равно выбирается
        await asg.choose_frequency(s, shop, 2)
        assert shop.target_per_week == 2 and shop.setup_step == "days"


async def test_owner_status_and_one_active_per_direction(world):
    uid = await create_user(world, levels={"activity.walk_20": {}}, onboarded=False)
    other = await create_user(world, telegram_id=888, levels={}, onboarded=False)
    async with world.session_factory() as s:
        active = await s.scalar(select(asg.Assignment).where(asg.Assignment.user_id == uid))
        with pytest.raises(asg.AssignmentError) as err:
            await asg.get_owned_setup(s, uid, active.id)  # уже active, не setup
        assert err.value.code == "not_found"
        with pytest.raises(asg.AssignmentError):
            await asg.create_setup_assignment(s, uid, await _level(s, "activity.walk_30"))
        mine = await asg.create_setup_assignment(s, uid, await _level(s, "nutrition.vegetables"))
        with pytest.raises(asg.AssignmentError):
            await asg.get_owned_setup(s, other, mine.id)  # чужое назначение
        assert (await asg.get_owned_setup(s, uid, mine.id)).id == mine.id
        # смена уровня на карточке заменяет setup-назначение
        replaced = await asg.create_setup_assignment(s, uid, await _level(s, "nutrition.meal_prep"))
        assert replaced.id != mine.id and replaced.level_snapshot["key"] == "nutrition.meal_prep"


def test_render_line_text_and_phrases():
    snap = {"checklist_template": "Прошлой ночью: отбой в {bedtime} ±30 минут & <b>", "rules": {}}
    assert asg.render_line_text(snap, {"bedtime": "23:00"}) == "Прошлой ночью: отбой в 23:00 ±30 минут &amp; &lt;b&gt;"
    snap = {"checklist_template": "Окно {wake_window}", "rules": {"wake_window_minutes": 120, "plan_b_wake_window_minutes": 180}}
    assert asg.render_line_text(snap, {"wake_window_start": "07:30"}) == "Окно 7:30–9:30"
    assert asg.render_line_text(snap, {"wake_window_start": "07:30"}, plan_b=True) == "Окно 7:30–10:30"
    assert asg.render_line_text(snap, {}) == "Окно —"
    assert asg.weekdays_phrase([5]) == "в субботу"
    assert asg.weekdays_phrase([5, 1]) == "во вт и сб"
    assert asg.weekdays_phrase([0, 2, 4]) == "в пн, ср и пт"
    assert asg.wake_window_text(time(23, 0), 120) == "23:00–1:00"


async def test_record_event_is_idempotent(world):
    uid = await create_user(world, levels={}, onboarded=False)
    async with world.session_factory() as s:
        args = dict(user_id=uid, kind="onboarding_completed", event_key=f"onboarding_completed:{uid}",
                    occurred_at=msk(2026, 12, 1))
        assert await record_event(s, **args) is True
        assert await record_event(s, **args) is False
        assert len(await _kinds(s)) == 1


async def test_toggle_all_days_requires_compatible_assignment_and_days_step(world):
    uid = await create_user(world, levels={}, onboarded=False)
    async with world.session_factory() as session:
        daily = await asg.create_setup_assignment(session, uid, await _level(session, "nutrition.vegetables"))
        with pytest.raises(asg.AssignmentError):
            await asg.toggle_all_days(session, daily)
        await asg.choose_frequency(session, daily, 4)
        await asg.toggle_all_days(session, daily)
        assert daily.planned_weekdays == list(range(7))
        assert daily.personal_per_week == 4 and daily.setup_step == "days"
        await asg.toggle_all_days(session, daily)
        assert daily.planned_weekdays == []
        await asg.toggle_all_days(session, daily)
        assert daily.planned_weekdays == list(range(7))
        await asg.toggle_day(session, daily, 6)
        assert asg.days_error(daily) is None
        await asg.toggle_all_days(session, daily)
        assert daily.planned_weekdays == list(range(7))

        weekly = await asg.create_setup_assignment(session, uid, await _level(session, "activity.strength_twice"))
        await asg.choose_frequency(session, weekly, 2)
        assert not asg.can_select_all_days(weekly)
        with pytest.raises(asg.AssignmentError) as error:
            await asg.toggle_all_days(session, weekly)
        assert error.value.code == "not_exact" and weekly.planned_weekdays == []
        weekly.target_per_week = weekly.personal_per_week = 7
        assert asg.can_select_all_days(weekly)
        await asg.toggle_all_days(session, weekly)
        assert weekly.planned_weekdays == list(range(7))
        assert asg.days_error(weekly) is None
        await asg.toggle_day(session, weekly, 6)
        assert asg.days_error(weekly) == "not_exact"
