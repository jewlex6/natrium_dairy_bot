"""Демо-сценарии прогрессии (задание B): подготовка → один реальный тик → ожидаемые сообщения и кнопки;
нажатия, идемпотентность, изоляция чужих данных, согласованность наград и статистики."""

from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from natrium.models import (
    AccessPeriod,
    ChecklistLine,
    DirectionWeek,
    HabitCheck,
    ProgramWeek,
    ProgressOffer,
)
from natrium.services import rewards
from natrium.services.demo import SCENARIOS
from natrium.services.demo.constants import DEMO_FUTURE_ACCESS_DAYS
from natrium.services.rewards import rebuild_rewards
from natrium.services.stats import user_stats
from tests.demo_helpers import DEMO_TG, counts, dworld, make_demo_user, prepare, snapshot  # noqa: F401
from tests.factories import assignments_of, callbacks_of, create_user, db_all, msk, outbox_of, play_week
from tests.test_demo_scenarios import NOW, find, texts
from tests.factories import authorization, habit_client, open_page, submit
from tests.test_onboarding import buttons

KEYS = ("accelerated", "raise_frequency", "low_performance", "habit_slipping", "level8_maintenance")
HISTORY_DAYS = {"accelerated": 7, "raise_frequency": 14, "low_performance": 14, "habit_slipping": 21,
                "level8_maintenance": 70}
CLOSED_WEEKS = {"accelerated": 0, "raise_frequency": 1, "low_performance": 1, "habit_slipping": 2,
                "level8_maintenance": 9}


async def tick_after(world, key: str):
    world.clock.set(NOW)
    uid = await make_demo_user(world)
    await prepare(world, uid, key)
    world.rec.calls.clear()
    await world.tick()
    return uid


async def one_offer(world, uid, kind) -> ProgressOffer:
    (offer,) = await db_all(world, ProgressOffer, ProgressOffer.user_id == uid, ProgressOffer.kind == kind)
    return offer


def test_registry_has_five_new_scenarios_with_texts():
    assert set(KEYS) <= set(SCENARIOS)
    for key in KEYS:
        sc = SCENARIOS[key]
        assert sc.title and sc.description and sc.expect and len(sc.key) <= 32


# --- форма истории ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", KEYS)
async def test_history_shape_open_last_day_and_access(dworld, key):
    w = dworld
    w.clock.set(NOW)
    uid = await make_demo_user(w)
    await prepare(w, uid, key)
    cls = await w.checklists(uid)
    assert len(cls) == HISTORY_DAYS[key]
    assert [c.closed_at is None for c in cls].count(True) == 1 and cls[-1].closed_at is None
    assert cls[-1].deadline_at <= NOW and all(c.delivery_state == "sent" and c.message_id is None for c in cls)
    weeks = [p.program_week for p in await db_all(w, ProgramWeek, ProgramWeek.user_id == uid, order=ProgramWeek.program_week)]
    assert weeks == list(range(1, CLOSED_WEEKS[key] + 1))
    async with w.session_factory() as s:
        ends = await s.scalar(select(func.max(AccessPeriod.ends_at)).where(AccessPeriod.user_id == uid))
    assert ends >= NOW + timedelta(days=DEMO_FUTURE_ACCESS_DAYS)


# --- 1. accelerated -----------------------------------------------------------------------------------------------------

async def test_accelerated_summary_checkpoint_then_card_with_already_doing(dworld, tmp_path, monkeypatch):
    w = dworld
    uid = await tick_after(w, "accelerated")
    summary, checkpoint = find(w, "Итоги недели 1"), find(w, "Чек-поинт")
    assert w.sends().index(summary) < w.sends().index(checkpoint)
    assert "Закреплено: «Прогулка 20 минут»" in summary.text and "Прогулка 20 минут: <b>6 из 6</b>" in summary.text
    assert "задание «Прогулка 20 минут» закреплено" in checkpoint.text and "Новое задание: <b>Силовая мини-тренировка</b>" in checkpoint.text
    assert checkpoint.reply_markup.inline_keyboard[0][0].web_app is not None
    (row,) = await db_all(w, DirectionWeek, DirectionWeek.user_id == uid, DirectionWeek.program_week == 1,
                          DirectionWeek.direction_code == "activity")
    assert (row.outcome, row.accelerated, row.done, row.level_position) == ("checkpoint", True, 6, 1)
    assert len(w.sends()) == 3  # итог, чек-поинт, чек-лист следующего дня
    (pending,) = await assignments_of(w, uid, "setup")
    w.clock.advance(seconds=1)  # Новый initData должен быть выпущен после сброса демо-профиля.
    async with habit_client(w, tmp_path, monkeypatch) as client:
        headers = authorization(DEMO_TG, w.clock.now())
        card = await open_page(client, headers, "tasks", f"setup:{pending.id}")
        await submit(client, headers, card, label="Уже делаю это")
    (setup,) = await assignments_of(w, uid, "setup")
    assert setup.level_snapshot["key"] == "activity.strength_mini" and setup.already_doing and setup.setup_step == "days"


# --- 2. raise_frequency ---------------------------------------------------------------------------------------------------

async def test_raise_frequency_offer_and_choice_changes_assignment(dworld):
    w = dworld
    uid = await tick_after(w, "raise_frequency")
    assert w.sends().index(find(w, "Итоги недели 2")) < w.sends().index(find(w, "Две недели подряд получается 3 из 7"))
    offer_msg = find(w, "Две недели подряд получается 3 из 7")
    offer = await one_offer(w, uid, "raise_frequency")
    assert offer.options == ["f:4", "f:5", "stay"] and offer.status == "open" and offer.source_week == 2
    assert buttons(offer_msg) == {"4 из 7 дней": f"po:{offer.id}:f:4", "5 из 7 дней": f"po:{offer.id}:f:5",
                                  "Оставить как есть": f"po:{offer.id}:stay"}
    assert (await assignments_of(w, uid, "active", direction="activity"))[0].personal_per_week == 3
    await w.press(f"po:{offer.id}:f:5", DEMO_TG, message_id=900)
    done = await one_offer(w, uid, "raise_frequency")
    assert (done.status, done.answer) == ("answered", "f:5")
    assert (await assignments_of(w, uid, "active", direction="activity"))[0].personal_per_week == 5
    (ev,) = [e for e in await events(w, "frequency_changed")]
    assert ev.payload["from_week"] == 3 and ev.payload["option"] == "f:5"


async def events(world, kind):
    from tests.factories import events_of

    return await events_of(world, kind)


# --- 3. low_performance ----------------------------------------------------------------------------------------------------

async def test_low_performance_offer_with_three_kinds_of_answers(dworld):
    w = dworld
    uid = await tick_after(w, "low_performance")
    assert w.sends().index(find(w, "Итоги недели 2")) < w.sends().index(find(w, "Две недели подряд меньше половины"))
    offer_msg = find(w, "Две недели подряд меньше половины")
    offer = await one_offer(w, uid, "low_performance")
    assert offer.options == ["f:3", "f:4", "f:5", "plan_b", "keep"] and offer.status == "open"
    assert buttons(offer_msg) == {
        "3 из 7 дней": f"po:{offer.id}:f:3", "4 из 7 дней": f"po:{offer.id}:f:4", "5 из 7 дней": f"po:{offer.id}:f:5",
        "Взять План Б": f"po:{offer.id}:plan_b", "Оставить цель": f"po:{offer.id}:keep"}
    await w.press(f"po:{offer.id}:plan_b", DEMO_TG, message_id=900)
    assert (await one_offer(w, uid, "low_performance")).answer == "plan_b"
    assert (await assignments_of(w, uid, "active", direction="activity"))[0].plan_b is True
    assert len(await events(w, "plan_b_started")) == 1


# --- 4. habit_slipping ---------------------------------------------------------------------------------------------------------

async def test_habit_slipping_second_no_gives_tips_or_return_offer(dworld):
    w = dworld
    uid = await tick_after(w, "habit_slipping")
    summary, check = find(w, "Итоги недели 3"), find(w, "Держится ли это сейчас")
    assert w.sends().index(summary) < w.sends().index(check) and "Держится ли это сейчас?" in check.text
    checks = await db_all(w, HabitCheck, HabitCheck.user_id == uid, order=HabitCheck.program_week)
    assert [(c.program_week, c.answer) for c in checks] == [(2, "no"), (3, None)]
    cid = checks[1].id
    assert buttons(check) == {"1 · Да": f"hc:{cid}:y", "1 · Иногда": f"hc:{cid}:s", "1 · Нет": f"hc:{cid}:n"}
    assert await db_all(w, ProgressOffer, ProgressOffer.user_id == uid) == []
    await w.press(f"hc:{cid}:n", DEMO_TG, message_id=900)
    offer = await one_offer(w, uid, "habit_slipping")
    assert offer.options == ["tips", "return"] and offer.status == "open" and offer.source_week == 3
    msg = find(w, "не держится. Это поправимо")  # предложение пришло сразу после нажатия, без ожидания тика
    assert buttons(msg) == {"Советы": f"po:{offer.id}:tips", "Вернуть привычку": f"po:{offer.id}:return"}
    await w.tick()
    assert len([m for m in w.sends() if "не держится. Это поправимо" in m.text]) == 1  # планировщик не дублирует
    await w.press(f"po:{offer.id}:tips", DEMO_TG, message_id=900)
    assert (await one_offer(w, uid, "habit_slipping")).status == "open"  # «Советы» оставляют «Вернуть привычку»
    await w.press(f"po:{offer.id}:return", DEMO_TG, message_id=900)
    # тик уже выдал чек-лист недели 4, поэтому возврат действует сразу: копия активна, «Белок» отложена
    (copy,) = [a for a in await assignments_of(w, uid, "active", direction="nutrition")]
    assert copy.return_of_assignment_id is not None and copy.level_snapshot["key"] == "nutrition.vegetables"
    (protein,) = await assignments_of(w, uid, "deferred", direction="nutrition")
    assert protein.level_snapshot["key"] == "nutrition.protein"


# --- 5. level8_maintenance -------------------------------------------------------------------------------------------------------

async def test_level9_checkpoint_then_maintenance(dworld):
    w = dworld
    uid = await tick_after(w, "level8_maintenance")
    summary, final, habits = find(w, "Итоги недели 10"), find(w, "Направление «Активность» пройдено"), find(w, "Держится ли это сейчас")
    order = w.sends()
    assert order.index(summary) < order.index(final) < order.index(habits)
    assert "поддержания" in final.text and callbacks_of(final.reply_markup) == []  # нового уровня нет: кнопки настройки нет
    rows = await db_all(w, DirectionWeek, DirectionWeek.user_id == uid, DirectionWeek.direction_code == "activity",
                        order=DirectionWeek.program_week)
    assert [r.level_position for r in rows] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 9]
    assert [r.outcome for r in rows] == ["checkpoint"] * 8 + ["success", "checkpoint"]
    workouts = await db_all(
        w, ChecklistLine, ChecklistLine.assignment_id == rows[8].assignment_id, ChecklistLine.answer == "done",
        order=ChecklistLine.id,
    )
    assert [line.workout_type for line in workouts] == ["strength", "strength", "other", "other"] * 2
    # поддержание: тик закрыл неделю 10 и выдал первый чек-лист недели 11 — задания в нём уже нет, привычка закреплена
    assert await assignments_of(w, uid, "active", "setup", "scheduled", direction="activity") == []
    (last,) = [a for a in await assignments_of(w, uid, "closed", direction="activity")
               if a.level_snapshot["key"] == "activity.combined_training"]
    assert (last.close_reason, last.ended_week) == ("consolidated", 11)
    assert callbacks_of(habits.reply_markup) and all(d.startswith("hc:") for d in callbacks_of(habits.reply_markup))
    # другие направления идут своим темпом: без чек-поинтов и карточек
    assert await assignments_of(w, uid, "setup") == []


# --- идемпотентность ----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", KEYS)
async def test_prepare_twice_gives_same_rows_and_no_old_messages(dworld, key):
    w = dworld
    w.clock.set(NOW)
    uid = await make_demo_user(w)
    runs = []
    for _ in range(2):
        rewards._rng.seed(7)  # фразы похвалы случайны, в том числе в истории (чек-поинты прошлых недель)
        await prepare(w, uid, key)
        w.rec.calls.clear()
        rewards._rng.seed(7)
        await w.tick()
        await w.tick()
        runs.append((await counts(w, uid), [(m.kind, m.state) for m in await outbox_of(w)], texts(w)))
    assert runs[0] == runs[1]
    assert len(runs[0][1]) == len({m.ref_key for m in await outbox_of(w)})
    if key != "accelerated":  # у «ускоренного» неделя 1 — и есть событие сценария; у остальных история в чат не уходит
        assert "Итоги недели 1</b>" not in "".join(runs[0][2])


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
    for key in KEYS:
        await prepare(w, demo_id, key)
        assert await snapshot(w, other) == before, key


# --- согласованность наград и статистики -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", KEYS)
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
        days = HISTORY_DAYS[key]  # дедлайн последнего дня уже прошёл: статистика считает его закрытым
        assert stats.points > 0 and stats.streak == stats.best_streak == days  # в истории заполнены все дни
        for window in (stats.w7, stats.w28):  # ни одного пропущенного дня в окнах 7/28
            assert window.filled_days == window.closed_days == window.valid_days > 0
        seen.append((stats.points, stats.streak, stats.best_streak, stats.freezes, stats.status_key, stats.w7, stats.w28,
                     [(d.code, [(lv.position, lv.state) for lv in d.levels]) for d in stats.levels]))
    assert seen[0] == seen[1]


async def test_level9_stats_show_activity_levels_passed(dworld):
    w = dworld
    w.clock.set(NOW)
    uid = await make_demo_user(w)
    await prepare(w, uid, "level8_maintenance")
    async with w.session_factory() as s:
        stats = await user_stats(s, uid, NOW)
    activity = next(d for d in stats.levels if d.code == "activity")
    assert [lv.position for lv in activity.levels][:9] == list(range(1, 10))
    assert [lv.state for lv in activity.levels][:8] == ["done"] * 8


@pytest.mark.parametrize("key", ["accelerated", "week_close", "stage_end", "habit_slipping"])
async def test_first_tick_sends_no_content_cards_of_history_days(dworld, key):
    """Карточки «Зачем / Как / Глубже» за прожитые дни истории помечены историческими: тик их не досылает.

    Ночью (00:30 МСК) следующий чек-лист ещё не выдан, и карточка последнего дня истории не считается «догонялкой»:
    без пометки истории тик прислал бы её поверх события сценария.
    """
    dworld.clock.set(msk(2026, 12, 10, 0, 30))
    uid = await make_demo_user(dworld)
    await prepare(dworld, uid, key)
    dworld.rec.calls.clear()
    await dworld.tick()
    sent_now = [m for m in await outbox_of(dworld, "content") if m.user_id == uid and m.state == "sent"
                and m.last_error is None]
    assert sent_now == [], [(m.ref_key, m.sent_at) for m in sent_now]
    assert not [t for t in texts(dworld) if "🔎 Глубже:" in t or "💡 Зачем:" in t or "🛠 Как:" in t]
