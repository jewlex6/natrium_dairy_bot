"""Награды (этап 04, фаза A): серия и заморозки, очки, статусы, достижения, похвала, пересборка.

Сквозные сценарии идут через Dispatcher (нажатия `cl:` / `mc:`) и планировщик с управляемым временем; сервисные —
через `mark_line` и `play_week`. Недели играются по утреннему режиму 8:30, первая отчётная дата — 30 ноября 2026.
"""

import asyncio
from datetime import date, time, timedelta

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, SendMessage
from sqlalchemy import delete, select, update

from natrium.models import (
    Assignment,
    BotOutbox,
    Checklist,
    PointsLedger,
    PraisePhrase,
    ProgressOffer,
    StreakDay,
    UserAchievement,
    UserEvent,
    UserRewards,
)
from natrium.seed.praise_data import PRAISE
from natrium.services import progression as prog
from natrium.services import rewards as rw
from natrium.services.access import grant_access
from natrium.services.rewards_rules import EFFECT_PARTY, status_for_points
from natrium.services.schedule import MORNING
from tests.factories import db_all, events_of, mark, msk, outbox_of, play_week, slot_of
from tests.test_progression import START, WALK, play, setup, week_start
from tests.telegram import net_error

VEG = {"nutrition.vegetables": {}}
ALL3 = {"nutrition": 7, "sleep": 7, "activity": 7}


# --- помощники -------------------------------------------------------------------------------------------------

async def rewards_of(world, uid) -> UserRewards:
    (row,) = await db_all(world, UserRewards, UserRewards.user_id == uid)
    return row


async def ledger(world, uid, reason=None):
    where = [PointsLedger.user_id == uid] + ([PointsLedger.reason == reason] if reason else [])
    return await db_all(world, PointsLedger, *where, order=PointsLedger.id)


async def achievements(world, uid) -> list[str]:
    return [a.achievement_key for a in await db_all(world, UserAchievement, UserAchievement.user_id == uid,
                                                    order=UserAchievement.id)]


async def streak_days(world, uid) -> list[str]:
    return [d.status for d in await db_all(world, StreakDay, StreakDay.user_id == uid, order=StreakDay.program_day_index)]


def toasts(world) -> list[str | None]:
    return [c.text for c in world.rec.sent(AnswerCallbackQuery)]


def texts_sent(world) -> list[str]:
    return [m.text for m in world.sends()]


def count_sent(world, needle: str) -> int:
    return sum(1 for t in texts_sent(world) if needle in t)


def letter(line, act: str) -> str:
    return "e" if line.kind == "weekly_offplan" else act


async def open_day(world, uid, i: int, *, first: date = START):
    """Слот чек-листа за день i (тик) → чек-лист."""
    await world.tick(slot_of(first + timedelta(days=i), MORNING, time(8, 30)))
    return await world.checklist(uid, first + timedelta(days=i))


async def press_day(world, uid, i: int, act: str | None, *, first: date = START):
    """День глазами пользователя: тик на слот и нажатия по сообщению бота (act: d | n | None — не отмечать)."""
    cl = await open_day(world, uid, i, first=first)
    if cl is not None and act:
        for line in await world.lines(cl.id):
            if line.answer is None:
                await world.press(f"cl:{line.id}:{letter(line, act)}", message_id=cl.message_id)
    return cl


async def service_day(world, uid, i: int, act: str | None, *, first: date = START):
    """То же сервисной отметкой (без Telegram-реакций)."""
    cl = await open_day(world, uid, i, first=first)
    if cl is not None and act:
        for line in await world.lines(cl.id):
            if line.answer is None:
                await mark(world, uid, line.id, letter(line, act))
    return cl


async def finish(world, last):
    """Дедлайн последнего дня и утро следующего: закрытие, затем сообщения очереди."""
    await world.tick(last.deadline_at)
    await world.tick(last.deadline_at + timedelta(hours=9))


# --- 1. «Не сегодня» во всех строках: серия +1, +5, итог дня с 🔥 ---------------------------------------------------

async def test_not_today_in_all_lines_counts_day_gives_five_points_and_shows_streak(world):
    uid = await setup(world, None)  # питание, сон, активность
    cl = await press_day(world, uid, 0, "n")
    assert [line.answer for line in await world.lines(cl.id)] == ["not_today"] * 3
    r = await rewards_of(world, uid)
    assert (r.points, r.streak, r.best_streak, r.freezes) == (5, 1, 1, 1)
    assert [(p.reason, p.points) for p in await ledger(world, uid)] == [("checklist_filled", 5)]
    summary = next(t for t in texts_sent(world) if "Итог дня" in t)
    assert "🔥 1 день" in summary and "+5 за день" in summary and "всего 5" in summary and "Старт" in summary
    assert "Новое достижение: Первый шаг" in summary  # достижение дня — строкой в итоге, не отдельным сообщением
    assert count_sent(world, "Новое достижение") == 1
    assert all(t in PRAISE["not_today"] for t in toasts(world))
    # в строках после «не сегодня» очков нет
    assert "+" not in "".join(m.text.split("\n\n")[1] for m in world.rec.screen() if "Чек-лист" in m.text)


async def test_done_toast_points_suffix_and_week_goal_phrase(world):
    uid = await setup(world, WALK)
    for i in range(7):
        cl = await press_day(world, uid, i, "d")
    set_by_day = [t for t in toasts(world)]
    assert all(t in PRAISE["done"] for t in set_by_day[:5])
    assert set_by_day[5] in PRAISE["week_goal"]  # шестая отметка — цель недели достигнута именно ей
    assert set_by_day[6] in PRAISE["done"]
    line = (await world.lines(cl.id))[0]
    shown = next(m for m in world.rec.screen() if m.id == cl.message_id)
    assert (line.answer, " +10" in shown.text) == ("done", True)
    assert [p.points for p in await ledger(world, uid, "daily_done")] == [10] * 7


async def test_perfect_day_gives_bonus_and_its_own_phrase(world):
    uid = await setup(world, None)
    cl = await press_day(world, uid, 0, "d")
    assert toasts(world)[0] in PRAISE["done"] and toasts(world)[1] in PRAISE["done"]
    assert toasts(world)[2] in PRAISE["perfect_day"]
    assert sorted((p.reason, p.points) for p in await ledger(world, uid)) == sorted(
        [("daily_done", 10)] * 3 + [("checklist_filled", 5), ("perfect_day", 10)])
    summary = next(t for t in texts_sent(world) if "Итог дня" in t)
    assert "+45 за день" in summary and "До чек-поинта:" in summary
    assert "🥦 2 недели" in summary  # ускорения нет: две успешные недели на цели
    assert cl.id


async def test_perfect_day_needs_three_done_and_offplan_done_counts(world):
    """Две строки «сделано» из двух — не идеальный день; внеплановое «Уже сделано» считается третьим."""
    uid = await setup(world, {"activity.walk_20": {}, "sleep.wake_window_2h": {},
                              "nutrition.meal_prep": {"days": [5]}})
    cl = await press_day(world, uid, 0, "d")  # две ежедневные строки + внеплановая «Уже сделано»
    lines = await world.lines(cl.id)
    assert sorted(line.kind for line in lines) == ["daily", "daily", "weekly_offplan"]
    assert len(await ledger(world, uid, "perfect_day")) == 1
    assert [p.points for p in await ledger(world, uid, "weekly_done")] == [20]
    cl2 = await press_day(world, uid, 1, "n")  # «не сегодня» идеального дня не даёт
    assert len(await ledger(world, uid, "perfect_day")) == 1 and cl2


# --- 2. пустой день: заморозка, обрыв, идемпотентность ---------------------------------------------------------------

async def test_empty_day_freeze_then_break_and_repeats_change_nothing(world):
    uid = await setup(world, VEG)
    await press_day(world, uid, 0, "n")
    d2 = await press_day(world, uid, 1, None)
    assert (await rewards_of(world, uid)).freezes == 1  # заморозка не тратится, пока день открыт
    assert await streak_days(world, uid) == ["filled"]
    d3 = await press_day(world, uid, 2, None)  # тик слота закрыл день 2
    r = await rewards_of(world, uid)
    assert (r.streak, r.freezes) == (1, 0) and await streak_days(world, uid) == ["filled", "frozen"]
    freeze_msgs = [t for t in texts_sent(world) if "заморозка" in t]
    assert len(freeze_msgs) == 1 and "Запас закончился" in freeze_msgs[0]
    (event,) = await events_of(world, "freeze_used")
    assert event.event_key == f"freeze_used:{d2.id}"
    await finish(world, d3)  # день 3 без отметок и без заморозок
    r = await rewards_of(world, uid)
    assert (r.streak, r.freezes, r.missed_run) == (0, 0, 2)
    assert await streak_days(world, uid) == ["filled", "frozen", "broken"]
    await world.tick(d3.deadline_at + timedelta(days=1))  # новый день выдан и закрыт пустым — это обычный ход серии
    before = (await db_all(world, StreakDay), await outbox_of(world), len(world.sends()))
    for _ in range(3):  # повторные тики и закрытия на том же времени ничего не меняют
        await world.tick(d3.deadline_at + timedelta(days=1))
    async with world.session_factory() as s:
        from natrium.services.checklists import close_checklist
        assert await close_checklist(s, d3.id, now=world.clock.now()) is None
        await rw.settle_streak(s, uid, world.clock.now())
        await s.commit()
    after = (await db_all(world, StreakDay), await outbox_of(world), len(world.sends()))
    assert [len(x) if not isinstance(x, int) else x for x in before] == [len(x) if not isinstance(x, int) else x for x in after]
    assert len(await events_of(world, "freeze_used")) == 1


async def test_freeze_message_with_spare_freeze_says_how_many_left(world):
    uid = await setup(world, VEG)
    await press_day(world, uid, 0, "n")
    async with world.session_factory() as s:
        (await rw.get_rewards(s, uid)).freezes = 2
        await s.commit()
    await press_day(world, uid, 1, None)
    await press_day(world, uid, 2, None)
    assert [t for t in texts_sent(world) if "заморозка" in t] == ["❄️ Вчера серию спасла заморозка, осталась 1."]
    assert (await rewards_of(world, uid)).streak == 1


async def test_open_day_stops_settlement_but_filled_next_day_shows_in_streak(world):
    """Порядок важен: открытый день останавливает расчёт; заполненный следующий день виден в серии для показа."""
    uid = await setup(world, VEG)
    await service_day(world, uid, 0, "n")
    d2 = await service_day(world, uid, 1, None)
    async with world.session_factory() as s:  # день 2 ещё открыт (как после смены режима «утро → вечер»)
        await s.execute(update(Checklist).where(Checklist.id == d2.id).values(deadline_at=msk(2027, 1, 1)))
        await s.commit()
    await service_day(world, uid, 2, "n")  # день 3 заполнен
    r = await rewards_of(world, uid)
    assert (r.streak, r.settled_day_index, r.freezes) == (1, 1, 1) and await streak_days(world, uid) == ["filled"]
    async with world.session_factory() as s:
        assert await rw.display_streak(s, uid) == 2
        assert (await rw.rewards_overview(s, uid)).streak == 2
        await s.execute(update(Checklist).where(Checklist.id == d2.id).values(deadline_at=msk(2026, 12, 1, 0, 0)))
        await s.commit()
    await world.tick(msk(2026, 12, 4, 9, 0))  # день 2 закрыт без отметок: заморозка, затем день 3 заполнен
    r = await rewards_of(world, uid)
    assert (r.streak, r.freezes, r.settled_day_index) == (2, 0, 3)
    assert await streak_days(world, uid) == ["filled", "frozen", "filled"]


# --- 3. идеальная неделя --------------------------------------------------------------------------------------------

async def test_perfect_week_freeze_points_achievement_and_idempotent_recalc(world):
    uid = await setup(world, None)
    await play_week(world, uid, week_start(1), ALL3)
    await world.tick(msk(2026, 12, 8, 8, 0))
    r = await rewards_of(world, uid)
    # 7 идеальных дней по 45 очков + 3 цели недели по 30
    assert (r.points, r.freezes, r.streak) == (7 * 45 + 90, 2, 7)
    assert len(await ledger(world, uid, "week_goal")) == 3
    assert {"first_step", "streak_7", "perfect_week"} <= set(await achievements(world, uid))
    (freeze,) = await events_of(world, "freeze_awarded")
    assert freeze.payload == {"week": 1, "capped": False}
    summary = next(m for m in await outbox_of(world, "week_summary") if "Итоги недели 1" in m.body)
    assert "+405 за неделю" in summary.body and "За идеальную неделю — новая заморозка" in summary.body
    assert "Идеальная неделя" in summary.body and "Неделя в ритме" not in summary.body  # веха 7 — в своём сообщении
    assert count_sent(world, "7 дней подряд") == 1

    await play_week(world, uid, week_start(2), ALL3)  # вторая идеальная неделя: заморозок уже 2
    r = await rewards_of(world, uid)
    assert r.freezes == 2
    assert (await events_of(world, "freeze_awarded"))[1].payload == {"week": 2, "capped": True}
    before = (r.points, len(await ledger(world, uid)), await achievements(world, uid))
    async with world.session_factory() as s:
        for week in (1, 2):
            await rw.apply_week_rewards(s, uid, week, world.clock.now())
            await rw.apply_week_rewards(s, uid, week, world.clock.now(), notify=False)
        await prog.close_due_weeks(s, uid, world.clock.now())
        await rw.rebuild_rewards(s, uid, world.clock.now())
        await s.commit()
    r = await rewards_of(world, uid)
    assert (r.points, len(await ledger(world, uid)), await achievements(world, uid)) == before
    assert r.freezes == 2


async def test_failed_direction_week_gives_no_week_goal_points_for_it(world):
    uid = await setup(world, None)
    await play_week(world, uid, week_start(1), {"nutrition": 7, "sleep": 7, "activity": 3})
    assert len(await ledger(world, uid, "week_goal")) == 2
    assert "perfect_week" not in await achievements(world, uid)
    assert await events_of(world, "freeze_awarded") == []


# --- 4. двойной и параллельный callback ------------------------------------------------------------------------------

async def test_double_and_parallel_callbacks_award_once(world):
    uid = await setup(world, VEG)
    cl = await open_day(world, uid, 0)
    (line,) = await world.lines(cl.id)
    data = f"cl:{line.id}:d"
    await asyncio.gather(world.press(data, message_id=cl.message_id), world.press(data, message_id=cl.message_id))
    await world.press(data, message_id=cl.message_id)
    assert [(p.reason, p.line_id) for p in await ledger(world, uid, "daily_done")] == [("daily_done", line.id)]
    r = await rewards_of(world, uid)
    assert (r.points, r.streak) == (15, 1)  # +10 за выполнение, +5 за заполненный чек-лист
    assert count_sent(world, "Итог дня") == 1
    shown = next(m for m in world.rec.screen() if m.id == cl.message_id)
    assert " +10" in shown.text
    assert toasts(world).count("Уже отмечено") >= 1


# --- 5. мини-челлендж -----------------------------------------------------------------------------------------------

async def test_challenge_fifty_once_and_explorer_after_four(world):
    uid = await setup(world, VEG)
    for week in (1, 2, 3, 4):
        if week > 1:
            await play(world, uid, week - 1, {"nutrition": 1}, days=7)
        checklist = await open_day(world, uid, (week - 1) * 7)
        message = next(m for m in world.rec.screen() if m.id == checklist.message_id)
        assert f"mc:{week}" in [button.callback_data for row in message.reply_markup.inline_keyboard for button in row]
        await world.press(f"mc:{week}:nutrition", message_id=checklist.message_id + 1000)
        await world.press(f"mc:{week}:nutrition", message_id=checklist.message_id + 1000)  # двойное нажатие
        rows = await ledger(world, uid, "challenge")
        assert len(rows) == week and all(p.points == 50 for p in rows)
        if week < 4:
            assert "explorer" not in await achievements(world, uid)
    assert "explorer" in await achievements(world, uid)
    assert count_sent(world, "Новое достижение: Исследователь") == 1
    assert [p.event_key for p in await ledger(world, uid, "challenge")] == [f"pts:challenge:{uid}:{w}:nutrition" for w in (1, 2, 3, 4)]
    assert "Челлендж отмечен! 🎯" in toasts(world)


# --- 6. возвращение -------------------------------------------------------------------------------------------------

async def test_comeback_after_three_missed_days_gives_twenty_and_achievement_once(world):
    uid = await setup(world, VEG)
    plan = ["n", None, None, None, "n", "n", "n", "n"]
    for i, act in enumerate(plan):
        last = await press_day(world, uid, i, act)
    await finish(world, last)
    assert await streak_days(world, uid) == ["filled", "frozen", "broken", "broken", "filled", "filled", "filled", "filled"]
    (row,) = await ledger(world, uid, "comeback")
    cls = await world.checklists(uid)
    assert (row.points, row.event_key) == (20, f"comeback:{cls[6].id}")  # третий заполненный день после перерыва
    assert (await achievements(world, uid)).count("comeback") == 1
    assert count_sent(world, "Новое достижение: Снова в игре") == 1
    assert (await rewards_of(world, uid)).streak == 4
    async with world.session_factory() as s:  # повторный расчёт и пересборка ничего не удваивают
        await rw.settle_streak(s, uid, world.clock.now())
        await rw.rebuild_rewards(s, uid, world.clock.now())
        await s.commit()
    assert len(await ledger(world, uid, "comeback")) == 1


async def test_comeback_after_access_gap_of_three_days_or_more(world):
    uid = await setup(world, VEG, access_days=3)
    for i in range(3):
        last = await service_day(world, uid, i, "n")
    assert (await rewards_of(world, uid)).streak == 3
    world.clock.set(msk(2026, 12, 10, 9, 0))  # доступа не было неделю
    async with world.session_factory() as s:
        await grant_access(s, user_id=uid, request_key="renew-after-gap-0000", now=world.clock.now(), days=28)
        await s.commit()
    reports = []
    for n in range(4):
        await world.tick(msk(2026, 12, 11 + n, 8, 30))
        cl = (await world.checklists(uid))[-1]
        reports.append(cl.report_date)
        for line in await world.lines(cl.id):
            await mark(world, uid, line.id, "n")
    assert (reports[0] - last.report_date).days - 1 >= 3  # разрыв дат из-за дней без доступа
    assert len(await ledger(world, uid, "comeback")) == 1 and "comeback" in await achievements(world, uid)
    r = await rewards_of(world, uid)
    assert r.streak == 7  # серия на время отсутствия доступа сохранилась


# --- 7. вехи и статус -----------------------------------------------------------------------------------------------

async def test_milestones_three_and_seven_one_message_each_with_effect(world):
    uid = await setup(world, VEG)
    for i in range(8):
        await press_day(world, uid, i, "n")
    for needle in ("3 дня подряд", "7 дней подряд"):
        (msg,) = [m for m in world.sends() if needle in m.text]
        assert msg.message_effect_id == EFFECT_PARTY
    seven = next(m for m in world.sends() if "7 дней подряд" in m.text)
    assert "Неделя в ритме" in seven.text  # достижение — в самом сообщении вехи
    assert count_sent(world, "Новое достижение: Неделя в ритме") == 1
    assert [e.payload["streak"] for e in await events_of(world, "streak_milestone")] == [3, 7]
    for extra in range(2):
        await world.tick(msk(2026, 12, 9 + extra, 8, 30))
    assert count_sent(world, "дня подряд") == 1 and count_sent(world, "7 дней подряд") == 1


async def test_status_rhythm_at_500_points_with_effect(world):
    uid = await setup(world, VEG)
    async with world.session_factory() as s:
        (await rw.get_rewards(s, uid)).points = 485
        await s.commit()
    assert status_for_points(499) == "start" and status_for_points(500) == "rhythm"
    cl = await press_day(world, uid, 0, "d")  # +10 +5 = 500
    r = await rewards_of(world, uid)
    assert (r.points, r.status_key) == (500, "rhythm")
    msg = next(m for m in world.sends() if "Новый статус" in m.text)
    assert "В ритме" in msg.text and msg.message_effect_id == EFFECT_PARTY
    assert "В ритме" in next(t for t in texts_sent(world) if "Итог дня" in t)
    assert [e.payload["status"] for e in await events_of(world, "status_reached")] == ["rhythm"]
    await press_day(world, uid, 1, "d")
    assert count_sent(world, "Новый статус") == 1 and cl


# --- 8. чек-поинт ---------------------------------------------------------------------------------------------------

async def test_checkpoint_gives_hundred_once_and_message_with_effect_and_phrase(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6})
    await play(world, uid, 2, {"activity": 6})
    await world.tick(msk(2026, 12, 15, 8, 0))
    (row,) = await ledger(world, uid, "checkpoint")
    (a,) = await db_all(world, Assignment, Assignment.checkpoint_week.is_not(None))
    assert (row.points, row.event_key, row.assignment_id) == (100, f"pts:checkpoint:{a.id}", a.id)
    msg = next(m for m in world.sends() if "Чек-поинт" in m.text)
    assert msg.message_effect_id == EFFECT_PARTY
    assert msg.text.split("\n\n")[0] in PRAISE["checkpoint"]
    assert len(await ledger(world, uid, "week_goal")) == 2
    async with world.session_factory() as s:
        await rw.apply_week_rewards(s, uid, 2, world.clock.now())
        await s.commit()
    assert len(await ledger(world, uid, "checkpoint")) == 1
    assert "first_checkpoint_activity" in await achievements(world, uid)
    week2 = next(m for m in await outbox_of(world, "week_summary") if "Итоги недели 2" in m.body)
    assert "Первый чек-поинт: активность" in week2.body  # достижение недели — в итоге недели, не отдельным сообщением
    assert not [t for t in texts_sent(world) if t.startswith("🏆") and "Первый чек-поинт" in t]  # отдельного сообщения нет


async def test_prep_step_gives_twenty_once(world):
    uid = await setup(world, WALK)
    await play(world, uid, 1, {"activity": 6})
    await play(world, uid, 2, {"activity": 6})
    (setup_a,) = await db_all(world, Assignment, Assignment.status == "setup")
    from tests.factories import complete_card

    await complete_card(world, setup_a.id, prep_done=True)
    rows = await ledger(world, uid, "prep_step")
    assert [(p.points, p.event_key) for p in rows] == [(20, f"pts:prep:{setup_a.id}")]
    async with world.session_factory() as s:
        assert not await rw.award_prep_step(s, setup_a, world.clock.now())  # повтор — ключ уже есть


# --- 9. пересборка --------------------------------------------------------------------------------------------------

async def snapshot(world, uid):
    r = await rewards_of(world, uid)
    return (r.points, r.streak, r.best_streak, r.freezes, r.status_key, r.settled_day_index,
            sorted(await achievements(world, uid)), sorted(p.event_key for p in await ledger(world, uid)),
            await streak_days(world, uid))


async def test_rebuild_on_history_without_rewards_matches_live_pass_and_is_idempotent(world):
    levels = {"nutrition.vegetables": {"prep_done": True}, "activity.walk_20": {}, "sleep.wake_window_2h": {}}
    uid = await setup(world, levels)
    await play_week(world, uid, week_start(1), {"nutrition": 7, "sleep": 6, "activity": 7})
    await world.press("mc:1")
    await play_week(world, uid, week_start(2), {"nutrition": 7, "sleep": 7, "activity": 5})
    await play_week(world, uid, week_start(3), {"nutrition": 4, "sleep": 7, "activity": 7})
    await world.tick(msk(2026, 12, 22, 8, 0))
    live = await snapshot(world, uid)
    assert live[0] > 0 and live[6] and live[8]
    async with world.session_factory() as s:  # «история без наград»
        for model in (PointsLedger, UserAchievement, StreakDay, UserRewards):
            await s.execute(delete(model).where(model.user_id == uid))
        await s.execute(delete(UserEvent).where(UserEvent.kind.in_((
            "streak_milestone", "freeze_awarded", "freeze_used", "status_reached", "achievement_unlocked",
            "comeback"))))
        await s.commit()
    async with world.session_factory() as s:
        report = await rw.rebuild_rewards(s, uid, world.clock.now())
        await s.commit()
    assert report.points == live[0]
    rebuilt = await snapshot(world, uid)
    assert rebuilt == live
    async with world.session_factory() as s:
        await rw.rebuild_rewards(s, uid, world.clock.now())
        await s.commit()
    assert await snapshot(world, uid) == live
    assert len(await events_of(world, "freeze_awarded")) == len({e.event_key for e in await events_of(world, "freeze_awarded")})


# --- похвала и outbox -----------------------------------------------------------------------------------------------

async def test_praise_never_repeats_last_phrase_and_respects_inactive(world):
    uid = await setup(world, VEG)
    async with world.session_factory() as s:
        seen = []
        for _ in range(60):
            seen.append(await rw.choose_praise(s, uid, "done"))
        await s.commit()
    assert all(a != b for a, b in zip(seen, seen[1:])) and set(seen) <= set(PRAISE["done"])
    assert len(set(seen)) > 5
    async with world.session_factory() as s:
        await s.execute(update(PraisePhrase).where(PraisePhrase.set_key == "done", PraisePhrase.position != 3)
                        .values(is_active=False))
        await s.commit()
    async with world.session_factory() as s:
        assert {await rw.choose_praise(s, uid, "done") for _ in range(5)} == {PRAISE["done"][2]}  # единственная


async def test_praise_sets_have_enough_short_phrases(world):
    async with world.session_factory() as s:
        for set_key in ("done", "not_today", "perfect_day", "week_goal", "raise_frequency", "checkpoint"):
            texts = (await s.scalars(select(PraisePhrase.text).where(PraisePhrase.set_key == set_key))).all()
            assert 20 <= len(texts) <= 30 and max(map(len, texts)) <= 80, set_key


async def test_raise_frequency_phrase_in_toast(world):
    uid = await setup(world, {"activity.walk_20": {"frequency": 3}})
    await play(world, uid, 1, {"activity": 3})
    await play(world, uid, 2, {"activity": 3})
    (offer,) = await db_all(world, ProgressOffer)
    await world.press(f"po:{offer.id}:f:4")
    assert toasts(world)[-1] in PRAISE["raise_frequency"]


async def test_effect_rejected_by_telegram_resends_without_effect_and_uncertain_not_repeated(world):
    uid = await setup(world, VEG)
    async with world.session_factory() as s:
        from natrium.services.progression_outbox import enqueue_message

        for key, effect in (("t:effect", EFFECT_PARTY), ("t:net", None)):
            await enqueue_message(s, user_id=uid, kind="milestone", ref_key=key, body=key, reply_markup=None,
                                  not_before=world.clock.now(), effect_id=effect)
        await s.commit()
    world.rec.fail_next(SendMessage, TelegramBadRequest(method=SendMessage(chat_id=1, text="x"),
                                                        message="Bad Request: message effect is invalid"))
    await world.scheduler._outbox()
    sent = [c for c in world.sends() if c.text == "t:effect"]
    assert [c.message_effect_id for c in sent] == [EFFECT_PARTY, None]
    world.rec.fail_next(SendMessage, net_error())
    async with world.session_factory() as s:
        from natrium.services.progression_outbox import enqueue_message

        await enqueue_message(s, user_id=uid, kind="milestone", ref_key="t:net2", body="t:net2", reply_markup=None,
                              not_before=world.clock.now(), effect_id=EFFECT_PARTY)
        await s.commit()
    await world.scheduler._outbox()
    await world.scheduler._outbox()
    assert len([c for c in world.sends() if c.text == "t:net2"]) == 1
    rows = {m.ref_key: m.state for m in await outbox_of(world)}
    assert rows["t:effect"] == "sent" and rows["t:net2"] == "uncertain"


async def test_ledger_and_achievements_are_unique_by_key(world):
    uid = await setup(world, VEG)
    now = world.clock.now()
    async with world.session_factory() as s:
        assert await rw.award(s, uid, reason="prep_step", key="pts:test:1", now=now)
        assert not await rw.award(s, uid, reason="prep_step", key="pts:test:1", now=now)
        assert await rw.unlock(s, uid, "explorer", source_key="t", context="challenge:1", now=now)
        assert not await rw.unlock(s, uid, "explorer", source_key="t", context="challenge:1", now=now)
        await s.commit()
    assert (await rewards_of(world, uid)).points == 20
    assert len(await ledger(world, uid)) == 1 and await achievements(world, uid) == ["explorer"]
    assert count_sent(world, "Исследователь") == 0  # сообщение уходит планировщиком или хендлером
    await world.tick(now)
    assert count_sent(world, "Новое достижение: Исследователь") == 1


# --- порядок блокировок и тихая инициализация ------------------------------------------------------------------------

async def test_mark_and_close_race_at_deadline_never_deadlock_and_keep_streak_consistent(world):
    """Отметка и закрытие по дедлайну одного чек-листа в двух сессиях: без исключений, один день серии, согласованно."""
    from natrium.services.checklists import close_checklist, mark_line

    uid = await setup(world, VEG)
    for i in range(4):
        cl = await open_day(world, uid, i)
        (line,) = await world.lines(cl.id)

        async def do_mark():
            async with world.session_factory() as s:
                result = await mark_line(s, user_id=uid, line_id=line.id, action="d",
                                         now=cl.deadline_at - timedelta(seconds=1))
                await s.commit()
                return result

        async def do_close():
            async with world.session_factory() as s:
                result = await close_checklist(s, cl.id, now=cl.deadline_at)
                await s.commit()
                return result

        results = await asyncio.wait_for(asyncio.gather(do_mark(), do_close(), return_exceptions=True), timeout=30)
        assert not [r for r in results if isinstance(r, BaseException)], results
        fresh = await world.checklist(uid, START + timedelta(days=i))
        assert fresh.closed_at is not None
        days = await streak_days(world, uid)
        assert len(days) == i + 1  # ровно один итог дня на чек-лист
        (row,) = await world.lines(cl.id)
        r = await rewards_of(world, uid)
        assert r.settled_day_index == i + 1
        if row.answer == "done":
            assert days[-1] == "filled" and fresh.completed_at is not None
        else:  # закрытие выиграло гонку: отметка поздняя, день пропущен (заморозка или обрыв)
            assert row.answer == "missed" and days[-1] in ("frozen", "broken")
        assert len(await ledger(world, uid, "checklist_filled")) == sum(1 for d in days if d == "filled")


async def test_startup_silently_initializes_rewards_for_existing_users(world):
    levels = {"nutrition.vegetables": {}, "activity.walk_20": {}, "sleep.wake_window_2h": {}}
    uid = await setup(world, levels)
    await play_week(world, uid, week_start(1), {"nutrition": 7, "sleep": 6, "activity": 7})
    await play_week(world, uid, week_start(2), {"nutrition": 7, "sleep": 7, "activity": 5})
    await world.tick(msk(2026, 12, 15, 8, 0))
    live = await snapshot(world, uid)
    async with world.session_factory() as s:  # пользователь «до этапа 04»: чек-листы есть, наград нет
        for model in (PointsLedger, UserAchievement, StreakDay, UserRewards):
            await s.execute(delete(model).where(model.user_id == uid))
        await s.execute(delete(UserEvent).where(UserEvent.kind.in_((
            "streak_milestone", "freeze_awarded", "freeze_used", "status_reached", "achievement_unlocked",
            "comeback"))))
        await s.execute(delete(BotOutbox))
        await s.commit()
    sends = len(world.sends())
    await world.new_scheduler().recover()
    assert await snapshot(world, uid) == live  # то же, что даёт rebuild
    assert await outbox_of(world) == [] and len(world.sends()) == sends  # ни одного сообщения награды
    await world.new_scheduler().recover()  # повторный старт ничего не меняет
    assert await snapshot(world, uid) == live


async def test_old_unsettled_days_are_settled_without_notifications(world):
    """Накопившаяся история без учёта (больше одного закрытого дня старше двух суток): вехи и заморозки молча."""
    uid = await setup(world, VEG)
    for i in range(5):
        await service_day(world, uid, i, "d")
    await world.tick(msk(2026, 12, 6, 8, 0))
    async with world.session_factory() as s:
        await s.execute(delete(UserEvent).where(UserEvent.kind.in_((
            "streak_milestone", "freeze_awarded", "freeze_used", "status_reached", "achievement_unlocked"))))
        for model in (PointsLedger, UserAchievement, StreakDay, UserRewards):
            await s.execute(delete(model).where(model.user_id == uid))
        await s.execute(delete(BotOutbox))
        await s.commit()
    await world.tick(msk(2026, 12, 20, 8, 0))  # две недели простоя: все дни старше двух суток
    async with world.session_factory() as s:
        await rw.settle_streak(s, uid, world.clock.now())
        await s.commit()
    assert (await rewards_of(world, uid)).streak >= 3
    assert not [m for m in await outbox_of(world) if m.kind in ("milestone", "freeze", "achievement", "status")]
