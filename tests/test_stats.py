"""Статистика и календарь (этап 04, фаза B): правила окон, значки месяца, экран «📊 Статистика» через Dispatcher.

Дни играются через планировщик и нажатия (как у пользователя); первая отчётная дата — 30 ноября 2026 (понедельник).
"""

from datetime import date

from sqlalchemy import select, update

from natrium.bot import keyboards as kb
from natrium.models import Checklist, StreakDay
from natrium.services.stats import (
    CAL_EMPTY,
    CAL_FILLED,
    CAL_FROZEN,
    CAL_NONE,
    CAL_OPEN,
    CAL_PART,
    CAL_PERFECT,
    month_calendar,
    percent,
    user_stats,
)
from tests.factories import mark
from tests.factories import actions, authorization, habit_client, open_page
from tests.test_hybrid_bot import app_pages
from tests.test_progression import setup
from tests.test_rewards import finish, open_day, press_day
from tests.telegram import text_update, tg_user

VEG = {"nutrition.vegetables": {}}
WEEKLY_STRENGTH = {"activity.strength_mini": {"days": [5]}, "nutrition.vegetables": {}}


async def stats(world, uid):
    async with world.session_factory() as s:
        return await user_stats(s, uid, world.clock.now())


async def calendar(world, uid, year, month):
    async with world.session_factory() as s:
        return await month_calendar(s, uid, year, month, world.clock.now())


def symbols(cal) -> dict[date, str]:
    return {c.day: c.symbol for week in cal.weeks for c in week if c.day is not None}


async def say(world, text: str, telegram_id: int = 777) -> None:
    await world.dp.feed_update(world.bot, text_update(text, tg_user(telegram_id)))


def test_percent_rounds_half_up_and_handles_empty():
    assert (percent(5, 6), percent(1, 3), percent(1, 8), percent(0, 0), percent(3, 3)) == (83, 33, 13, 0, 100)


# --- 1. «Не сегодня» во всех строках: заполнение 100%, выполнение 0 из N ----------------------------------------------

async def test_not_today_everywhere_gives_full_fill_and_zero_execution(world, tmp_path, monkeypatch):
    uid = await setup(world, None)
    cl = await press_day(world, uid, 0, "n")
    await finish(world, cl)
    s = await stats(world, uid)
    assert (s.w7.valid_days, s.w7.filled_days, s.w7.fill_percent) == (1, 1, 100)
    assert [(d.done, d.opportunities, d.percent) for d in s.w7.directions] == [(0, 1, 0)] * 3
    await say(world, kb.BTN_STATS)
    assert app_pages(world.sends()[-1].reply_markup) == {"stats"}
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await open_page(client, authorization(777, world.clock.now()), "stats")
    assert data["page"] == "stats"
    [window] = [card for card in data["cards"] if card.get("title") == "Последние 7 закрытых дней"]
    assert {metric["label"]: metric["value"] for metric in window["metrics"]} == {
        "Заполнение": "100% · 1 / 1",
        "Питание": "0% · 0 / 1",
        "Сон": "0% · 0 / 1",
        "Активность": "0% · 0 / 1",
    }


# --- 2. пустое окно и направление без возможностей ---------------------------------------------------------------------

async def test_empty_window_and_direction_without_opportunities(world, tmp_path, monkeypatch):
    uid = await setup(world, VEG)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        empty = await open_page(client, authorization(777, world.clock.now()), "stats")
    windows = [card for card in empty["cards"] if card.get("title", "").startswith("Последние")]
    assert len(windows) == 3
    assert all(metric["value"] == "—" for card in windows for metric in card["metrics"])
    cl = await press_day(world, uid, 0, "d")
    await finish(world, cl)
    s = await stats(world, uid)
    by_code = {d.code: d for d in s.w28.directions}
    assert (by_code["nutrition"].done, by_code["nutrition"].opportunities) == (1, 1)
    assert by_code["sleep"].opportunities == 0 and by_code["sleep"].percent == 0  # без деления на ноль
    async with habit_client(world, tmp_path, monkeypatch) as client:
        filled = await open_page(client, authorization(777, world.clock.now()), "stats")
    [window] = [card for card in filled["cards"] if card.get("title") == "Последние 28 закрытых дней"]
    assert {"label": "Сон", "value": "—"} in window["metrics"]
    assert {"label": "Питание", "value": "100% · 1 / 1"} in window["metrics"]


# --- 3. не доставленный день исключён из обоих процентов -------------------------------------------------------------

async def test_undelivered_day_is_excluded_from_both_percentages(world):
    uid = await setup(world, VEG)
    c0 = await press_day(world, uid, 0, "d")
    c1 = await open_day(world, uid, 1)
    async with world.session_factory() as s:  # день 1 так и не дошёл до пользователя
        await s.execute(update(Checklist).where(Checklist.id == c1.id).values(
            sent_at=None, message_id=None, delivery_state="failed"))
        await s.commit()
    await finish(world, c1)
    s = await stats(world, uid)
    assert (s.w7.closed_days, s.w7.valid_days, s.w7.filled_days) == (2, 1, 1)
    nutrition = next(d for d in s.w7.directions if d.code == "nutrition")
    assert (nutrition.done, nutrition.opportunities) == (1, 1)
    assert c0.id != c1.id


# --- 4. перенос — не возможность; внеплановая строка — только если выполнена ------------------------------------------

async def test_postponed_is_not_an_opportunity_and_offplan_counts_only_when_done(world):
    uid = await setup(world, {"nutrition.meal_prep": {"days": [0]}, "activity.strength_mini": {"days": [5]}})
    c0 = await open_day(world, uid, 0)
    meal_prep, offplan0 = await world.lines(c0.id)
    assert (meal_prep.kind, offplan0.kind) == ("weekly_planned", "weekly_offplan")
    await mark(world, uid, meal_prep.id, "p")  # перенос на завтра
    c1 = await open_day(world, uid, 1)
    carried, offplan1 = await world.lines(c1.id)
    await mark(world, uid, carried.id, "d")
    await mark(world, uid, offplan1.id, "e")  # внеплановое «Уже сделано»
    await finish(world, c1)
    s = await stats(world, uid)
    by_code = {d.code: d for d in s.w28.directions}
    # день 0: перенос и неотмеченная внеплановая строка — не возможности; день 1: оба выполнены
    assert (by_code["nutrition"].done, by_code["nutrition"].opportunities) == (1, 1)
    assert (by_code["activity"].done, by_code["activity"].opportunities) == (1, 1)
    assert s.w28.valid_days == 2


# --- 5. календарь: значки, совпадение со streak_days и процентами, навигация ---------------------------------------------------

async def build_history(world):
    """Дни 0–4 закрыты (полностью / не сегодня / частично / пусто / пусто), день 5 открыт, день 6 ещё не выдан."""
    uid = await setup(world, None)
    await press_day(world, uid, 0, "d")
    await press_day(world, uid, 1, "n")
    c2 = await open_day(world, uid, 2)
    for line in await world.lines(c2.id):
        await mark(world, uid, line.id, "d" if line.direction_code == "nutrition" else "n")
    await open_day(world, uid, 3)  # не отмечено: заморозка
    c4 = await open_day(world, uid, 4)  # не отмечено: серия прервана
    await world.tick(c4.deadline_at)  # закрытие дней 0–4
    await open_day(world, uid, 5)  # открытый
    return uid


async def test_calendar_symbols_match_streak_days_and_percentages(world):
    uid = await build_history(world)
    nov, dec = await calendar(world, uid, 2026, 11), await calendar(world, uid, 2026, 12)
    shown = {**symbols(nov), **symbols(dec)}
    assert shown[date(2026, 11, 30)] == CAL_PERFECT
    assert shown[date(2026, 12, 1)] == CAL_FILLED
    assert shown[date(2026, 12, 2)] == CAL_PART
    assert shown[date(2026, 12, 3)] == CAL_FROZEN
    assert shown[date(2026, 12, 4)] == CAL_EMPTY
    assert shown[date(2026, 12, 5)] == CAL_OPEN
    assert shown[date(2026, 12, 6)] == CAL_NONE and shown[date(2026, 12, 31)] == CAL_NONE
    async with world.session_factory() as s:  # те же дни в streak_days
        by_date = {d.report_date: d.status for d in (await s.scalars(select(StreakDay))).all()}
    assert by_date[date(2026, 12, 3)] == "frozen" and by_date[date(2026, 12, 4)] == "broken"
    assert [d for d, sym in shown.items() if sym == CAL_FROZEN] == [d for d, st in by_date.items() if st == "frozen"]
    # проценты окна и календарь считают одно и то же
    s = await stats(world, uid)
    closed = [d for d, sym in shown.items() if sym in (CAL_PERFECT, CAL_PART, CAL_FILLED, CAL_EMPTY, CAL_FROZEN)]
    assert (s.w28.valid_days, s.w28.closed_days) == (5, 5) and len(closed) == 5
    assert s.w28.filled_days == sum(1 for d in closed if shown[d] in (CAL_PERFECT, CAL_PART, CAL_FILLED)) == 3
    assert sum(d.done for d in s.w28.directions) == 3 + 1  # день 0: три выполнено, день 2: одно
    assert (s.w28.fill_percent, s.w7.fill_percent) == (60, 60)
    # окно 7 берёт 7 последних закрытых дней, а не календарную неделю
    assert s.w7.closed_days == 5


async def test_calendar_navigation_and_bounds_in_mini_app(world, tmp_path, monkeypatch):
    await build_history(world)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        stats_screen = await open_page(client, headers, "stats")
        [link] = [action for action in actions(stats_screen) if action["label"] == "Календарь"]
        assert link["target"] == "month:2026-12"
        month = await open_page(client, headers, "stats", link["target"])
        assert "Декабрь 2026" in month["cards"][0]["title"]
        assert not any(
            cell is not None and cell["symbol"] == CAL_PERFECT
            for week in month["cards"][0]["calendar"]["weeks"] for cell in week
        )
        nav = {action["label"]: action for action in actions(month)}
        assert "Следующий месяц" not in nav
        previous = await open_page(client, headers, "stats", nav["Предыдущий месяц"]["target"])
        assert "Ноябрь 2026" in previous["cards"][0]["title"]
        assert any(
            cell is not None and cell["symbol"] == CAL_PERFECT
            for week in previous["cards"][0]["calendar"]["weeks"] for cell in week
        )
        assert "Предыдущий месяц" not in {action["label"] for action in actions(previous)}
        assert any(action["page"] == "stats" and "target" not in action for action in actions(previous))


async def test_stats_screen_matches_service(world, tmp_path, monkeypatch):
    uid = await setup(world, None)
    cl = await press_day(world, uid, 0, "d")
    await finish(world, cl)
    expected = await stats(world, uid)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        data = await open_page(client, authorization(777, world.clock.now()), "stats")
    metrics = {metric["label"]: metric["value"] for metric in data["cards"][0]["metrics"]}
    assert metrics["Серия"] == str(expected.streak)
    assert metrics["Очки"] == str(expected.points)
    assert metrics["Статус"] == expected.status_title
    assert metrics["Заморозки"] == str(expected.freezes)
