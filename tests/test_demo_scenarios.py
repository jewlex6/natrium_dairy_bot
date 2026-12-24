"""Демо-сценарии: подготовка → один реальный тик → ожидаемые сообщения; идемпотентность, изоляция, согласованность."""

from datetime import date

import pytest
from aiogram.methods import SendMessage, SendPhoto
from sqlalchemy import select

from natrium.models import ProgramWeek, TelegramUser
from natrium.services.access import grant_access
from natrium.services.demo import (
    SCENARIOS,
    DemoDisabled,
    DemoNotAllowed,
    request_next_day,
)
from natrium.services import rewards
from natrium.services.rewards import rebuild_rewards
from natrium.services.stats import user_stats
from tests.demo_helpers import DEMO_TG, counts, dworld, make_demo_user, prepare, snapshot  # noqa: F401
from tests.factories import assignments_of, callbacks_of, create_user, msk, outbox_of, play_week
from tests.test_onboarding import last, to_initial_assignments
from tests.factories import actions, authorization, habit_client, open_page, submit

NOW = msk(2026, 12, 9, 12, 0)  # среда
ALL = ("new_student", "week_close", "expired", "stage_end")


def texts(world) -> list[str]:
    return [c.text for c in world.sends()]


def find(world, part: str) -> SendMessage:
    return next(c for c in world.sends() if part in c.text)


async def tick_after(world, key: str):
    world.clock.set(NOW)
    uid = await make_demo_user(world)
    await prepare(world, uid, key)
    world.rec.calls.clear()
    await world.tick()
    return uid


def test_registry_has_four_scenarios_with_texts():
    assert set(ALL) <= set(SCENARIOS)
    for sc in SCENARIOS.values():
        assert sc.title and sc.description and sc.expect and len(sc.key) <= 32


# --- по сценариям -----------------------------------------------------------------------------------------------------

async def test_week_close_summary_checkpoint_and_card(dworld, tmp_path, monkeypatch):
    w = dworld
    uid = await tick_after(w, "week_close")
    summary, checkpoint = find(w, "Итоги недели 2"), find(w, "Чек-поинт")
    assert "Итоги недели 1" not in "".join(texts(w))  # история не пересылается
    assert w.sends().index(summary) < w.sends().index(checkpoint)
    assert checkpoint.reply_markup.inline_keyboard[0][0].web_app is not None
    assert "Прогулка 20 минут" in checkpoint.text and "Силовая мини-тренировка" in checkpoint.text
    assert len(w.sends()) == 3  # итог, чек-поинт и чек-лист следующего дня
    assert [c.report_date for c in await w.checklists(uid)][-1] == date(2026, 12, 8)
    (pending,) = await assignments_of(w, uid, "setup")
    w.clock.advance(seconds=1)  # Новый initData должен быть выпущен после сброса демо-профиля.
    async with habit_client(w, tmp_path, monkeypatch) as client:
        headers = authorization(DEMO_TG, w.clock.now())
        card = await open_page(client, headers, "tasks", f"setup:{pending.id}")
    assert any(action["label"] == "Уже делаю это" for action in actions(card))


async def test_stage_end_summary_image_survey_in_order(dworld):
    w = dworld
    await tick_after(w, "stage_end")
    order = [type(c).__name__ + ":" + (getattr(c, "text", None) or getattr(c, "caption", "")) for c in w.rec.calls
             if isinstance(c, (SendMessage, SendPhoto))]
    summary = next(i for i, t in enumerate(order) if "Итоги недели 4" in t)
    photo = next(i for i, t in enumerate(order) if t.startswith("SendPhoto") and "Итоги этапа 1" in t)
    survey = next(i for i, t in enumerate(order) if "Опрос по итогам этапа 1" in t)
    assert summary < photo < survey
    assert "Итоги недели 3" not in "".join(order)
    assert any(d.startswith("sv:") and d.endswith(":mood:great") for d in callbacks_of(find(w, "Опрос").reply_markup))


async def test_expired_has_no_new_checklists_and_start_shows_expiry(dworld):
    w = dworld
    uid = await tick_after(w, "expired")
    assert len(await w.checklists(uid)) == 14 and w.sends() == []
    await w.command("/start", DEMO_TG)
    assert "Доступ закончился" in last(w).text


async def test_expired_resumes_after_grant_and_next_day(dworld):
    w = dworld
    uid = await tick_after(w, "expired")
    async with w.session_factory() as s:
        before = await user_stats(s, uid, w.clock.now())
        await grant_access(s, user_id=uid, request_key="demo-test-renew-0001", now=w.clock.now())
        user = await s.get(TelegramUser, uid)
        await request_next_day(s, user, w.clock.now(), w.settings)
        await s.commit()
    await w.tick()
    cls = await w.checklists(uid)
    assert len(cls) == 15 and cls[-1].program_day_index == 15 and cls[-1].delivery_state == "sent"
    assert len([m for m in w.sends() if "Чек-лист за" in m.text]) == 1
    async with w.session_factory() as s:
        after = await user_stats(s, uid, w.clock.now())
    assert (after.points, after.levels, after.streak) == (before.points, before.levels, before.streak)


async def test_new_student_start_greeting_and_first_card(dworld, tmp_path, monkeypatch):
    w = dworld
    w.clock.set(NOW)
    uid = await make_demo_user(w)
    await prepare(w, uid, "new_student")
    await w.tick()
    assert w.sends() == []  # до /start тишина
    await w.command("/start", DEMO_TG)
    assert "Настрой программу в приложении" in last(w).text
    button = last(w).reply_markup.inline_keyboard[0][0]
    assert button.web_app is not None
    w.clock.advance(seconds=1)  # Новый initData должен быть выпущен после сброса демо-профиля.
    async with habit_client(w, tmp_path, monkeypatch) as client:
        headers = authorization(DEMO_TG, w.clock.now())
        data = await to_initial_assignments(client, headers)
        card = await submit(client, headers, data, label="Настроить задание")
    assert "Овощи" in str(card)
    assert any(action["label"] == "Уже делаю это" for action in actions(card))


# --- идемпотентность ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", ALL)
async def test_prepare_twice_gives_same_rows_and_no_old_messages(dworld, key):
    w = dworld
    w.clock.set(NOW)
    uid = await make_demo_user(w)
    runs = []
    for _ in range(2):
        await prepare(w, uid, key)
        w.rec.calls.clear()
        rewards._rng.seed(7)  # фразы похвалы случайны
        await w.tick()
        await w.tick()  # повторный тик ничего не добавляет
        runs.append((await counts(w, uid), [(m.kind, m.state) for m in await outbox_of(w)], texts(w)))
    assert runs[0] == runs[1]
    assert len(runs[0][1]) == len({m.ref_key for m in await outbox_of(w)})  # без дублей


async def test_other_student_data_is_untouched(dworld):
    w = dworld
    w.clock.set(msk(2026, 11, 30, 9, 0))
    other = await create_user(w, telegram_id=555, levels={"activity.walk_20": {}}, access_days=300,
                              start_date=date(2026, 11, 30))
    await play_week(w, other, date(2026, 11, 30), {"activity": 6})
    demo_id = await make_demo_user(w)
    w.clock.set(NOW)
    before = await snapshot(w, other)
    assert before["checklists"] and before["points_ledger"]
    for key in ALL:
        await prepare(w, demo_id, key)
        assert await snapshot(w, other) == before, key


# --- согласованность наград и статистики ----------------------------------------------------------------------------------

@pytest.mark.parametrize("key", ("week_close", "expired", "stage_end"))
async def test_rewards_match_rebuild_and_user_stats(dworld, key):
    w = dworld
    w.clock.set(NOW)
    uid = await make_demo_user(w)
    seen = []
    for _ in range(2):
        await prepare(w, uid, key)
        async with w.session_factory() as s:
            stats = await user_stats(s, uid, NOW)
            report = await rebuild_rewards(s, uid, NOW)  # повторная пересборка ничего не меняет
            again = await user_stats(s, uid, NOW)
            await s.commit()
        assert stats == again
        assert (stats.points, stats.streak, stats.best_streak, stats.freezes) == (
            report.points, report.streak, report.best_streak, report.freezes)
        assert stats.points > 0 and stats.streak > 0
        assert stats.w7.filled_days and stats.w28.filled_days
        seen.append((stats.points, stats.streak, stats.best_streak, stats.freezes, stats.status_key, stats.w7, stats.w28,
                     [(d.code, [(lv.position, lv.state) for lv in d.levels]) for d in stats.levels]))
    assert seen[0] == seen[1]  # id назначений в уровнях отличаются, поэтому сравниваем без них


async def test_history_has_real_weeks_and_open_last_day(dworld):
    w = dworld
    uid = await tick_after_prepare_only(w, "week_close")
    cls = await w.checklists(uid)
    assert len(cls) == 14 and [c.closed_at is None for c in cls].count(True) == 1 and cls[-1].closed_at is None
    assert cls[-1].deadline_at <= NOW and all(c.delivery_state == "sent" for c in cls)
    async with w.session_factory() as s:
        weeks = list((await s.scalars(select(ProgramWeek.program_week).where(ProgramWeek.user_id == uid))).all())
    assert weeks == [1]
    assert all(c.message_id is None for c in cls)


async def tick_after_prepare_only(world, key):
    world.clock.set(NOW)
    uid = await make_demo_user(world)
    await prepare(world, uid, key)
    return uid


# --- страж ----------------------------------------------------------------------------------------------------------------

async def test_service_refuses_without_demo_mode_or_flag(world, dworld):
    uid = await make_demo_user(world)  # world — без DEMO_MODE
    other = await make_demo_user(world, telegram_id=DEMO_TG + 1, is_demo=False)
    async with world.session_factory() as s:
        user = await s.get(TelegramUser, uid)
        for sc in SCENARIOS.values():
            with pytest.raises(DemoDisabled):
                await sc.prepare(s, user, NOW, world.settings)
        with pytest.raises(DemoDisabled):
            await request_next_day(s, user, NOW, world.settings)
    async with dworld.session_factory() as s:
        plain = await s.get(TelegramUser, other)
        for sc in SCENARIOS.values():
            with pytest.raises(DemoNotAllowed):
                await sc.prepare(s, plain, NOW, dworld.settings)
        with pytest.raises(DemoNotAllowed):
            await request_next_day(s, plain, NOW, dworld.settings)
