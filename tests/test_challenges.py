"""Мини-челленджи недели: места уровней, отметка, чат и Mini App."""
from datetime import date, timedelta

import pytest
from sqlalchemy import delete, select

from natrium.bot import keyboards as kb
from natrium.models import ChallengeCompletion, Level, LevelChallenge, PointsLedger
from natrium.services.challenges import challenges_for_week, complete_challenge, current_challenges
from natrium.services.checklists import load_snapshot
from natrium.services.rewards import rebuild_rewards
from natrium.services.week_summary import build_week_summary_data
from tests.factories import (
    HABITS, assignments_of, authorization, complete_card, create_user, events_of, habit_client, msk, open_page,
    play_week,
)
from tests.telegram import text_update, tg_user

START = date(2026, 11, 30)
VEG = {"nutrition.vegetables": {}}
BUY = "Спланировать и купить овощи на неделю"
COLORS = "Есть овощи разных цветов и бобовые хотя бы 2 раза за неделю"


async def user(world, levels=None, **kw) -> int:
    world.clock.set(msk(2026, 11, 30, 9, 0))
    return await create_user(world, levels=VEG if levels is None else levels, start_date=START, access_days=100, **kw)


async def place(session, level_key: str, week: int) -> LevelChallenge:
    return await session.scalar(
        select(LevelChallenge).join(Level, Level.id == LevelChallenge.level_id)
        .where(Level.key == level_key, LevelChallenge.week == week))


async def texts(session, uid: int, week: int) -> dict[str, str | None]:
    return {c.direction: c.text for c in await challenges_for_week(session, uid, week)}


async def points_of(session, uid: int) -> dict[str, int]:
    return dict((await session.execute(select(PointsLedger.event_key, PointsLedger.points).where(
        PointsLedger.user_id == uid, PointsLedger.reason == "challenge"))).all())


async def test_places_alternate_and_start_from_the_assignment_week(world):
    uid = await user(world)
    late = await user(world, {"nutrition.vegetables": {"starts_program_week": 3}}, telegram_id=778)
    async with world.session_factory() as s:
        assert [(await texts(s, uid, week))["nutrition"] for week in (1, 2, 3, 4)] == [BUY, COLORS, BUY, COLORS]
        assert (await texts(s, late, 2))["nutrition"] is None
        assert [(await texts(s, late, week))["nutrition"] for week in (3, 4)] == [BUY, COLORS]
        assert await challenges_for_week(s, uid, 0) == []


async def test_each_direction_has_its_row_with_skips_and_missing_assignment(world):
    uid = await user(world, {"nutrition.water": {}, "activity.walk_20": {}})
    async with world.session_factory() as s:
        first = await challenges_for_week(s, uid, 1)
        assert [(c.direction, c.emoji, c.title, c.points) for c in first] == [
            ("nutrition", "🥦", "Питание", 50), ("sleep", "😴", "Сон", 50), ("activity", "🚶", "Активность", 50)]
        assert [c.text is None for c in first] == [False, True, False]  # у сна нет назначения
        second = await texts(s, uid, 2)  # у вторых недель этих уровней — пропуски
        assert second == {"nutrition": None, "sleep": None, "activity": None}
        assert (await complete_challenge(s, uid, 1, "sleep", world.clock.now())).status == "unavailable"


async def test_own_points_one_mark_and_completion_keeps_text(world):
    uid = await user(world, {"nutrition.vegetables": {}, "activity.walk_20": {}})
    await play_week(world, uid, START, {}, days=1, close=False)
    now = world.clock.now()
    async with world.session_factory.begin() as s:
        row = await place(s, "nutrition.vegetables", 1)
        row.points = 120
    async with world.session_factory.begin() as s:
        assert (await complete_challenge(s, uid, 1, "nutrition", now)).status == "ok"
        assert (await complete_challenge(s, uid, 1, "nutrition", now)).status == "already"
        assert (await complete_challenge(s, uid, 1, "unknown", now)).status == "unavailable"
        assert await points_of(s, uid) == {f"pts:challenge:{uid}:1:nutrition": 120}
    async with world.session_factory.begin() as s:
        row = await place(s, "nutrition.vegetables", 1)
        row.text, row.points = None, 10
        walk = await place(s, "activity.walk_20", 1)
        walk.text, walk.points = "Новый текст из админки", 70
    async with world.session_factory.begin() as s:
        nutrition, _, activity = await current_challenges(s, uid)
        assert (nutrition.completed, nutrition.text, nutrition.points) == (True, BUY, 120)
        assert (activity.completed, activity.text, activity.points) == (False, "Новый текст из админки", 70)
        assert (await complete_challenge(s, uid, 1, "activity", now)).status == "ok"
        # досчёт наград берёт очки из отметки и повторно не начисляет
        await rebuild_rewards(s, uid, now)
        await rebuild_rewards(s, uid, now)
        assert await points_of(s, uid) == {
            f"pts:challenge:{uid}:1:nutrition": 120, f"pts:challenge:{uid}:1:activity": 70}
    events = await events_of(world, "challenge_completed")
    assert [e.event_key for e in events] == [
        f"challenge_completed:{uid}:1:nutrition", f"challenge_completed:{uid}:1:activity"]


async def test_current_and_previous_week_only(world):
    uid = await user(world)
    await play_week(world, uid, START, {})
    await play_week(world, uid, START + timedelta(days=7), {})
    [checklist] = await play_week(world, uid, START + timedelta(days=14), {}, days=1, close=False)
    now = world.clock.now()
    async with world.session_factory.begin() as s:
        for week in (0, 1, 4):
            assert (await complete_challenge(s, uid, week, "nutrition", now)).status == "unavailable"
        assert (await complete_challenge(s, uid, 2, "nutrition", now)).status == "ok"
        assert (await complete_challenge(s, uid, 3, "nutrition", now)).status == "ok"
        snap = await load_snapshot(s, checklist.id, now=now)
        assert [(c.direction, c.completed) for c in snap.challenges] == [("nutrition", True)]
        summary = await build_week_summary_data(s, uid, 2)
        assert summary["challenges"] == [
            {"week": 2, "direction": "nutrition", "text": COLORS, "points": 50, "completed": True}]


@pytest.mark.parametrize("completed", [False, True])
async def test_level_change_in_the_middle_of_a_week(world, completed):
    uid = await user(world)
    await play_week(world, uid, START, {"nutrition": 6})
    await play_week(world, uid, START + timedelta(days=7), {"nutrition": 6})
    [checklist] = await play_week(world, uid, START + timedelta(days=14), {}, days=1, close=False)
    [card] = await assignments_of(world, uid, "setup", direction="nutrition")
    async with world.session_factory.begin() as s:
        assert (await texts(s, uid, 3))["nutrition"] == BUY
        if completed:
            assert (await complete_challenge(s, uid, 3, "nutrition", world.clock.now())).status == "ok"
    result = await complete_card(world, card.id, already_doing=True)
    assert result.applied_now and result.redraw_checklist_ids == [checklist.id]
    async with world.session_factory() as s:
        [nutrition, *_] = await challenges_for_week(s, uid, 3)
        expected = BUY if completed else "Спланировать и купить белок на неделю"
        assert (nutrition.text, nutrition.completed) == (expected, completed)
        assert (await texts(s, uid, 2))["nutrition"] == COLORS  # прошлая неделя — по своему уровню


async def test_checklist_without_lines_comes_once_a_week_for_an_open_challenge(world, monkeypatch):
    async def no_lines(*args, **kwargs):
        return []

    monkeypatch.setattr("natrium.services.checklists._compose_lines", no_lines)
    uid = await user(world)
    first = await play_week(world, uid, START, {}, days=2, close=False)
    assert first[0].message_id is not None and first[1].message_id is None
    async with world.session_factory.begin() as s:
        assert (await complete_challenge(s, uid, 1, "nutrition", world.clock.now())).status == "ok"
    rest = await play_week(world, uid, START + timedelta(days=2), {}, days=5)
    assert all(c.message_id is None for c in rest)
    [next_week] = await play_week(world, uid, START + timedelta(days=7), {}, days=1, close=False)
    assert next_week.message_id is not None


async def test_custom_level_without_rows_has_no_challenge(world):
    uid = await user(world)
    async with world.session_factory.begin() as s:
        level_id = await s.scalar(select(Level.id).where(Level.key == "nutrition.vegetables"))
        await s.execute(delete(LevelChallenge).where(LevelChallenge.level_id == level_id))
    async with world.session_factory() as s:
        assert (await texts(s, uid, 1))["nutrition"] is None


def inline(message) -> list[tuple[str, str]]:
    rows = message.reply_markup.inline_keyboard if message.reply_markup else []
    return [(b.text, b.callback_data) for row in rows for b in row]


def shown(world, message_id: int):
    return next(m for m in world.rec.screen() if m.id == message_id)


def toast(world) -> str | None:
    from aiogram.methods import AnswerCallbackQuery

    return world.rec.sent(AnswerCallbackQuery)[-1].text


async def press_reply_button(world) -> None:
    await world.dp.feed_update(world.bot, text_update(kb.BTN_CHALLENGES, tg_user(777)))


def test_habit_menu_has_the_challenges_button():
    assert [[b.text for b in row] for row in kb.habit_menu().keyboard] == [
        ["📋 Чек-лист", "🎯 Мини-челленджи"], ["🍽 Дневник питания", "Открыть Натриум"]]


async def test_chat_list_marks_each_direction_and_redraws_checklist(world):
    uid = await user(world, {"nutrition.vegetables": {}, "activity.walk_20": {}})
    await press_reply_button(world)
    assert world.sends()[-1].text == "Челленджи появятся вместе с первым чек-листом."

    [checklist] = await play_week(world, uid, START, {}, days=1, close=False)
    message = shown(world, checklist.message_id)
    assert "🎯 Мини-челленджи недели: выполнено 0 из 2" in message.text
    assert ("🎯 Мини-челленджи", "mc:1") in inline(message)

    await world.press("mc:1", message_id=checklist.message_id)
    listing = world.rec.screen()[-1]
    assert listing.text == (
        "🎯 <b>Мини-челленджи недели 1</b>\n\n"
        f"🥦 Питание · +50 очков\n{BUY}\n\n"
        "😴 Сон\nНа этой неделе нет челленджа\n\n"
        "🚶 Активность · +50 очков\nПодниматься по лестнице вместо лифта")
    assert inline(listing) == [
        ("Отметить: 🥦 Питание", "mc:1:nutrition"), ("Отметить: 🚶 Активность", "mc:1:activity")]

    await world.press("mc:1:nutrition", message_id=listing.id)
    assert toast(world) == "Челлендж отмечен! 🎯"
    assert "🥦 Питание · ✅ выполнено" in shown(world, listing.id).text
    assert inline(shown(world, listing.id)) == [("Отметить: 🚶 Активность", "mc:1:activity")]
    assert "выполнено 1 из 2" in shown(world, checklist.message_id).text
    await world.press("mc:1:nutrition", message_id=listing.id)
    assert toast(world) == "Уже отмечено."
    for data in ("mc:9", "mc:9:nutrition"):
        await world.press(data, message_id=listing.id)
        assert toast(world) == "Этот челлендж уже неактуален."
    await press_reply_button(world)
    assert "✅ выполнено" in world.sends()[-1].text
    async with world.session_factory() as s:
        assert list(await s.scalars(select(ChallengeCompletion.direction_code))) == ["nutrition"]


def card(screen: dict) -> dict:
    [found] = [c for c in screen["cards"] if c.get("view", {}).get("type") == "challenges"]
    return found


async def test_chat_and_mini_app_share_marks(world, tmp_path, monkeypatch):
    uid = await user(world, {"nutrition.vegetables": {}, "activity.walk_20": {}})
    await play_week(world, uid, START, {}, days=1, close=False)
    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        for page in ("home", "tasks"):
            found = card(await open_page(client, headers, page))
            assert found["title"] == "🎯 Мини-челленджи недели 1" and found["view"]["week"] == 1
            nutrition, sleep, activity = found["view"]["rows"]
            assert (nutrition["text"], nutrition["points"], nutrition["completed"]) == (BUY, 50, False)
            assert nutrition["mark"]["label"] == "Отметить"
            assert sleep == {"code": "sleep", "emoji": "😴", "title": "Сон", "completed": False}
            assert [a["label"] for a in found["actions"]] == ["Отметить: 🥦 Питание", "Отметить: 🚶 Активность"]

        await world.press("mc:1:nutrition")
        home = await open_page(client, headers, "home")
        nutrition, _, activity = card(home)["view"]["rows"]
        assert nutrition["completed"] and "mark" not in nutrition

        response = await client.post(HABITS, headers=headers, json={"action": activity["mark"]["action"]})
        assert response.status_code == 200, response.text
        assert response.json()["notice"] == "Мини-челлендж выполнен!"
        assert all(row.get("mark") is None for row in card(response.json())["view"]["rows"])
    await press_reply_button(world)
    assert world.sends()[-1].text.count("✅ выполнено") == 2
    assert world.sends()[-1].reply_markup is None


async def test_no_card_before_the_first_week_and_no_diary_card(world, tmp_path, monkeypatch):
    uid = await user(world, {"nutrition.food_diary": {}})
    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        home = await open_page(client, headers, "home")
        assert not [c for c in home["cards"] if c.get("view", {}).get("type") == "challenges"]
        await play_week(world, uid, START, {}, days=1, close=False)
        headers = authorization(777, world.clock.now())
        for page in ("home", "tasks"):
            screen = await open_page(client, headers, page)
            assert card(screen)
            assert "Пищевой дневник" not in [c.get("title") for c in screen["cards"]]
