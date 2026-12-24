"""Навигация и состояние программы в Mini App."""

from urllib.parse import parse_qs, urlsplit

from natrium.bot import keyboards as kb
from natrium.models import PointsLedger, UserProfile
from tests.factories import assignments_of, db_all
from tests.factories import HABITS, actions, authorization, habit_client, open_page, submit
from tests.test_onboarding import profile, say
from tests.test_progression import play, setup


def web_page(button):
    return parse_qs(urlsplit(button.web_app.url).query)["page"][0]


async def test_menu_links_open_habit_screens(world, tmp_path, monkeypatch):
    await setup(world, None)
    await world.command("/start")
    await say(world, kb.BTN_APP)
    pages = {web_page(world.sends()[-1].reply_markup.inline_keyboard[0][0])}
    for command in ("tasks", "settings", "path", "stats", "achievements", "library"):
        await world.command(f"/{command}")
        pages.add(web_page(world.sends()[-1].reply_markup.inline_keyboard[0][0]))
    assert pages == {"home", "tasks", "settings", "path", "stats", "achievements", "library"}
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        for page in pages:
            data = await open_page(client, headers, page)
            assert data["page"] == page and data["cards"]
        home = await open_page(client, headers, "home")
        assert {action["page"] for action in actions(home)} == pages - {"home"} | {"diary"}


async def test_menu_text_preserves_legacy_pending_input(world):
    uid = await setup(world, None)
    async with world.session_factory.begin() as session:
        saved = await session.get(UserProfile, uid)
        saved.awaiting_input = "settings:timezone"
    await say(world, kb.BTN_STATS)
    assert web_page(world.sends()[-1].reply_markup.inline_keyboard[0][0]) == "stats"
    saved = await profile(world, uid)
    assert saved.awaiting_input == "settings:timezone" and saved.timezone == "Europe/Moscow"


async def test_preparation_in_mini_app_awards_points_once(world, tmp_path, monkeypatch):
    uid = await setup(world, {"nutrition.vegetables": {}})
    (assignment,) = await assignments_of(world, uid, "active")
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        data = await open_page(client, headers, "tasks")
        assert all(action["label"] != "Сделано" and "action" not in action for action in actions(data))
        [about] = [card["view"]["about"] for card in data["cards"] if card.get("view", {}).get("about")]
        assert about["page"] == "tasks" and about["target"] == f"card:{assignment.id}"
        assert about in actions(data)
        data = await open_page(client, headers, about["page"], about["target"])
        [done] = [action for action in actions(data) if action["label"] == "Сделано"]
        data = await submit(client, headers, data, label="Сделано")
        assert "Подготовительный шаг выполнен" == data["notice"]
        assert not any(action["label"] == "Сделано" for action in actions(data))
        assert (await client.post(HABITS, headers=headers, json={"action": done["action"]})).status_code == 409
    (completed,) = await assignments_of(world, uid, "active")
    assert completed.id == assignment.id and completed.prep_step_done_at is not None
    assert [row.points for row in await db_all(world, PointsLedger, PointsLedger.user_id == uid)] == [20]


async def test_path_and_tasks_link_to_same_checkpoint_assignment(world, tmp_path, monkeypatch):
    uid = await setup(world, {"nutrition.vegetables": {}})
    await play(world, uid, 1, {"nutrition": 6})
    await play(world, uid, 2, {"nutrition": 6})
    (pending,) = await assignments_of(world, uid, "setup")
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        path = await open_page(client, headers, "path", "nutrition")
        tasks = await open_page(client, headers, "tasks")
        for data in (path, tasks):
            assert any(action.get("target") == f"setup:{pending.id}" for action in actions(data))
        card = await open_page(client, headers, "tasks", f"setup:{pending.id}")
        assert "Белок: 2–3 порции в день (порция — с ладонь)" in str(card)


async def test_settings_goal_keeps_exact_user_text(world, tmp_path, monkeypatch):
    uid = await setup(world, None)
    goal = "<b>Больше энергии</b> & сон"
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        data = await open_page(client, headers, "settings")
        [target] = [card["field"] for card in data["cards"] if card.get("field", {}).get("label") == "Долгосрочная цель"]
        response = await client.post(HABITS, headers=headers, json={"action": target["action"], "value": goal})
        assert response.status_code == 200
        data = await open_page(client, headers, "settings")
        assert any(card.get("field", {}).get("value") == goal for card in data["cards"])
    assert (await profile(world, uid)).goal_long == goal
