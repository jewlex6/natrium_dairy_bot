"""Редизайн Mini App: контракт `Card.view` / `Screen.hero`, сложность уровней, изученные материалы, тексты."""

import asyncio
import json
import os
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import func, select, text

from natrium.cli import alembic_config
from natrium.models import ContentItem, ContentProgress, Level
from natrium.seed.texts_data import BOT_TEXTS
from natrium.services import content_progress
from natrium.services.assignments import level_snapshot
from natrium.services.catalog import seed_catalog
from natrium.services.catalog_admin import ValidationFailed, update_level
from natrium.services.habit_actions import HeroTitle, Screen
from natrium.services.path import level_infos, snapshot_difficulty
from natrium.services.progression_messages import render_tips
from natrium.services.texts import load_texts
from tests.factories import HABITS, actions, authorization, create_user, habit_client, open_page
from tests.redesign_scenes import onboarding_scenes, program_scenes, study_action
from tests.test_admin_catalog import edit_level, form, get_level
from tests.test_progression import setup

HERO_TYPES = {"title", "streak", "task", "direction", "shelf", "onboarding"}
VIEW_TYPES = {
    "checklist", "next_checklist", "sections", "challenges", "task", "task_what", "why", "prep", "material", "heading",
    "rope", "ladder", "transition", "points", "plates", "donuts", "explain", "medal", "topic", "levels_row", "filter",
    "pager", "mode", "time", "timezone", "reminders", "goal", "setup", "coupons", "finish",
}
DIFFICULTIES = [1, 1, 2, 2, 3, 3, 4, 5]
FIXTURES = Path(__file__).resolve().parent.parent / "docs" / "design" / "redesign" / "fixtures"


def views(scene):
    return [card["view"] for card in scene["cards"] if "view" in card]


def views_of(scene, kind):
    return [view for view in views(scene) if view["type"] == kind]


@pytest.fixture
async def scenes(world, tmp_path, monkeypatch):
    async with habit_client(world, tmp_path, monkeypatch) as client:
        result = await program_scenes(world, client)
        result.update(await onboarding_scenes(world, client))
    return result


def test_screens_have_strict_models():
    # Лишнее поле в view или hero не проходит: контракт совпадает с TypeScript один в один.
    with pytest.raises(ValueError):
        Screen.model_validate({"page": "home", "title": "x", "cards": [{"view": {"type": "heading", "text": "a", "x": 1}}]})
    with pytest.raises(ValueError):
        Screen.model_validate({"page": "home", "title": "x", "hero": {"type": "title", "title": "a", "x": 1}, "cards": []})
    with pytest.raises(ValueError):
        Screen.model_validate({"page": "home", "title": "x", "cards": [{"view": {"type": "unknown"}}]})
    assert Screen(page="home", title="x", hero=HeroTitle(title="a"), cards=[]).hero.type == "title"


async def test_every_view_and_hero_type_appears_on_its_screen(scenes):
    seen_views, seen_heroes = set(), set()
    for scene in scenes.values():
        Screen.model_validate(scene)  # ответ API снова проходит через строгие модели
        seen_heroes.update([scene["hero"]["type"]] if "hero" in scene else [])
        seen_views.update(view["type"] for view in views(scene))
    assert seen_heroes == HERO_TYPES
    assert seen_views == VIEW_TYPES
    assert "hero" not in scenes["stats_calendar"] or scenes["stats_calendar"]["hero"]["type"] == "title"
    assert all("view" not in card for card in scenes["stats_calendar"]["cards"])


async def test_home_streak_checklist_and_sections(scenes):
    home = scenes["home"]
    hero = home["hero"]
    assert hero["type"] == "streak" and hero["week"] == 3 and hero["stage"] == "1 «Фундамент»"
    assert [day["label"] for day in hero["days"]] == ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    assert {day["state"] for day in hero["days"]} <= {"done", "frozen", "today", "missed", "future", "off"}
    assert hero["points"] > 0 and hero["status"] and home["title"] == "Натриум"
    [checklist] = views_of(home, "checklist")
    assert [row["state"] for row in checklist["rows"]] == ["done", "wait", "wait"]
    assert checklist["date"].startswith("ПН · 14.12") and checklist["rows"][0]["emoji"]
    [slot] = views_of(home, "next_checklist")
    assert slot["time"] == "08:30" and slot["relative"].startswith("через ")
    assert [view["type"] for view in views(home)][-2:] == ["next_checklist", "sections"]
    assert not views_of(home, "freeze_purchase")  # покупка живёт в статистике
    [sections] = views_of(home, "sections")
    assert {link["page"] for link in sections["links"]} == {
        "tasks", "settings", "stats", "path", "achievements", "library", "diary",
    }


async def test_tasks_screen_orders_challenge_heading_and_tasks_with_difficulty(scenes):
    tasks = scenes["tasks"]
    order = [view["type"] for view in views(tasks)]
    assert order[:2] == ["challenges", "heading"] and set(order[2:]) == {"task"}
    [challenges] = views_of(tasks, "challenges")
    assert [row["code"] for row in challenges["rows"]] == ["nutrition", "sleep", "activity"]
    assert views_of(tasks, "heading")[0]["text"] == "Основные задания"
    [new] = [view for view in views_of(tasks, "task") if view.get("is_new")]
    by_direction = {view["direction"]: view for view in views_of(tasks, "task") if not view.get("is_new")}
    assert set(by_direction) == {"Питание", "Сон", "Активность"}
    assert new["direction"] == "Питание" and new["primary"]["target"].startswith("setup:") and new["level"] == 2
    assert new["difficulty"] == 1 and "week_total" not in new
    assert by_direction["Питание"]["level"] == 1 and by_direction["Питание"]["about"]
    sleep = by_direction["Сон"]
    assert sleep["level"] == 1 and sleep["week_total"] == 6 and sleep["goal"] == "6 в неделю"
    assert sleep["about"]["target"].startswith("card:")
    assert all("prep" not in view for view in views_of(tasks, "task"))
    assert tasks["hero"] == {"type": "title", "title": "Мои задания", "text": "Неделя 3"}
    # из действий с отметкой — только мини-челленджи
    assert all(action["label"] != "Сделано" and ("action" not in action or action["label"].startswith("Отметить: "))
               for action in actions(tasks))


async def test_task_card_shows_what_why_prep_and_materials(scenes):
    card = scenes["tasks_card_sleep"]
    hero = card["hero"]
    assert hero["type"] == "task" and hero["direction"] == "Сон" and hero["level"] == 1
    assert hero["difficulty"] == 1 and hero["week_total"] == 6
    kinds = [view["type"] for view in views(card)]
    assert kinds[:3] == ["task_what", "why", "prep"] and kinds[3] == "heading"
    [what] = views_of(card, "task_what")
    assert what["window"] == {"from": "07:00", "to": "09:00"} and "⏰ Окно 2 ч" in what["chips"]
    [prep] = views_of(card, "prep")
    assert prep["points"] == 20 and prep["done"] is False and prep["action"]["label"] == "Сделано"
    assert prep["action"]["action"] and prep["action"] in actions(card)
    [completed_prep] = views_of(scenes["tasks_card_activity"], "prep")
    assert completed_prep["done"] is True and "action" not in completed_prep
    materials = views_of(card, "material")
    assert materials and any(item["ready"] and item.get("study") and item.get("url") for item in materials)
    assert any(not item["ready"] and "ещё не готов" in item["text"] for item in materials)
    assert [view["text"] for view in views_of(card, "heading")] == ["Посмотреть", "Почитать глубже"]


async def test_stats_path_and_achievements_views(scenes):
    stats = scenes["stats"]
    [points] = views_of(stats, "points")
    assert points["freeze"]["type"] == "freeze_purchase" and points["freeze"]["price"] == 200
    assert [step["from"] for step in points["ladder"]] == [0, 500, 1500, 3500, 6000]
    assert points["points"] > 0 and points["calendar"]["page"] == "stats" and points["next_hint"].startswith("До «")
    [plates] = views_of(stats, "plates")
    assert [row["title"] for row in plates["rows"]] == ["Питание", "Сон", "Активность"]
    [donuts] = views_of(stats, "donuts")
    assert donuts["items"][0]["label"] == "Заполнение" and len(donuts["items"]) == 4
    assert views_of(stats, "explain")[0]["title"] == "Как считается статистика"
    assert {card["title"] for card in stats["cards"]} >= {"Прогресс", "Как считается статистика"}

    path = scenes["path"]
    assert path["hero"]["type"] == "title" and path["progress"]["total"] == 26
    ropes = views_of(path, "rope")
    assert [rope["total"] for rope in ropes] == [9, 8, 9] and ropes[0]["done"] == 1
    assert ropes[0]["open"]["target"] == "nutrition" and not ropes[0]["maintenance"]

    direction = scenes["path_nutrition"]
    assert direction["hero"]["type"] == "direction" and direction["hero"]["total"] == 9
    [ladder] = views_of(direction, "ladder")
    assert [level["difficulty"] for level in ladder["levels"]] == DIFFICULTIES + [5]
    assert [level["state"] for level in ladder["levels"]][:3] == ["done", "pending", "locked"]
    assert ladder["levels"][2]["note"] == "Откроется позже"
    assert ladder["levels"][1]["action"]["target"].startswith("setup:")
    [transition] = views_of(direction, "transition")
    assert len(transition["steps"]) == 3 and transition["text"]

    achievements = scenes["achievements"]
    medals = views_of(achievements, "medal")
    assert len(medals) == 19 and any(medal.get("unlocked") for medal in medals)
    assert [view["text"] for view in views_of(achievements, "heading")][0] == "Открытые"


async def test_library_topics_shelf_filter_and_pager(scenes):
    before = {view["title"]: view for view in views_of(scenes["library_before"], "topic")}
    assert before["Питание"]["studied"] == 0 and before["Питание"]["total"] > 0
    library = scenes["library"]
    topics = {view["title"]: view for view in views_of(library, "topic")}
    assert list(topics) == ["Питание", "Сон", "Активность", "Привычки"]
    assert topics["Питание"]["studied"] == 2 and topics["Привычки"]["separate"] is True
    assert not any(topics[name]["separate"] for name in ("Питание", "Сон", "Активность"))
    assert [view["type"] for view in views(library)][0] == "heading"
    assert views(library)[-1]["type"] == "explain"

    topic = scenes["library_nutrition_0"]
    hero = topic["hero"]
    assert hero["type"] == "shelf" and hero["studied"] == 2 and hero["total"] == topics["Питание"]["total"]
    assert hero["hint"].startswith("Ещё ")
    order = [view["type"] for view in views(topic)]
    assert order[:2] == ["levels_row", "filter"] and order[-1] == "pager"
    [levels] = views_of(topic, "levels_row")
    assert levels["general"]["selected"] is True and levels["general"]["open"]["target"] == "nutrition:0"
    numbers = [item["level"] for item in levels["items"]]
    assert numbers == sorted(set(numbers)) and len(numbers) > 2
    assert levels["items"][0]["state"] == "current" and levels["items"][0]["open"]
    assert all(item["state"] == "locked" and "open" not in item for item in levels["items"][1:])
    assert not any(item["selected"] for item in levels["items"])
    assert [item["difficulty"] for item in levels["items"][:3]] == DIFFICULTIES[:3]
    chosen = scenes["library_nutrition_level"]
    [row] = views_of(chosen, "levels_row")
    assert row["general"]["selected"] is False and [item["selected"] for item in row["items"]].count(True) == 1
    assert chosen["hero"] == hero and not views_of(chosen, "pager")
    [pager] = views_of(topic, "pager")
    assert pager["total"] == hero["total"] and pager["shown"] == min(8, hero["total"])
    assert "next" not in pager and "prev" not in pager
    items = views_of(topic, "material")
    assert sum(item["studied"] for item in items) == 2

    [flt] = views_of(topic, "filter")
    assert flt["items"][0]["label"] == "Все" and flt["items"][0]["selected"] and flt["items"][0]["count"] == hero["total"]
    podcasts = scenes["library_nutrition_0_podcast"]
    [chosen] = views_of(podcasts, "filter")
    assert [item["selected"] for item in chosen["items"]].count(True) == 1
    assert all(item["kind"] == "podcast" for item in views_of(podcasts, "material"))
    assert podcasts["hero"]["total"] == hero["total"]  # полка считается по всей теме, а не по фильтру


async def test_pager_and_filter_targets_keep_the_selected_kind(world, tmp_path, monkeypatch):
    from tests.test_library import add_items

    await create_user(world, levels={})
    await add_items(world, "sleep", 10, source_type="video", tag="v")
    await add_items(world, "sleep", 9, source_type="card", tag="c")
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        first = await open_page(client, headers, "library", "sleep:0")
        [pager] = views_of(first, "pager")
        assert (pager["shown"], pager["total"], pager["next"]["target"]) == (8, 19, "sleep:1") and "prev" not in pager
        [flt] = views_of(first, "filter")
        assert [(item["count"], item["open"]["target"]) for item in flt["items"]] == [
            (19, "sleep:0"), (10, "sleep:0:video"), (9, "sleep:0:card"),
        ]
        video = await open_page(client, headers, "library", "sleep:0:video")
        assert [item["selected"] for item in views_of(video, "filter")[0]["items"]] == [False, True, False]
        assert views_of(video, "pager")[0]["next"]["target"] == "sleep:1:video"
        last = await open_page(client, headers, "library", "sleep:1:video")
        [pager] = views_of(last, "pager")
        assert (pager["shown"], pager["total"], pager["prev"]["target"]) == (10, 10, "sleep:0:video")
        assert "next" not in pager and len(views_of(last, "material")) == 2
        for target in ("sleep:0:unknown", "sleep:level:1:video"):
            response = await client.get(HABITS, headers=headers, params={"page": "library", "target": target})
            assert response.status_code == 404


async def test_settings_views(scenes):
    settings = scenes["settings"]
    assert settings["hero"]["title"] == "Настройки"
    assert [view["type"] for view in views(settings)] == ["mode", "time", "timezone", "reminders", "goal", "goal"]
    [timezone] = views_of(settings, "timezone")
    assert timezone["value"] == "Europe/Moscow" and "Москва" in timezone["label"] and timezone["field"]["type"] == "timezone"
    assert timezone["detect"]["label"] == "Определить по телефону"
    [mode] = views_of(settings, "mode")
    assert mode["value"] == "morning" and mode["morning"]["selected"] and mode["hint_evening"]
    [time] = views_of(settings, "time")
    assert (time["value"], time["from"], time["to"]) == ("08:30", "03:00", "13:59") and time["field"]["type"] == "time"
    [reminders] = views_of(settings, "reminders")
    assert reminders["enabled"] is True and reminders["toggle"]["label"] == "Отключить"
    goals = views_of(settings, "goal")
    assert [goal["style"] for goal in goals] == ["bib", "note"] and goals[0]["label"] == "Моя цель на год"


async def test_onboarding_steps_have_hero_and_views(scenes):
    expected = {
        "onboarding_timezone": ("timezone", 1), "onboarding_mode": ("mode", 2), "onboarding_time": ("time", 3),
        "onboarding_goal": ("goal", 4), "onboarding_goal_short": ("goal", 5), "onboarding_tasks": ("setup", 6),
    }
    for name, (kind, step) in expected.items():
        scene = scenes[name]
        assert scene["hero"]["type"] == "onboarding" and scene["hero"]["step"] == step, name
        assert scene["hero"]["steps"] == 9 and scene["hero"]["title"]
        assert kind in {view["type"] for view in views(scene)}, name
    labels = {name: scenes[name]["hero"]["label"] for name in expected}
    assert labels == {
        "onboarding_timezone": "Часовой пояс", "onboarding_mode": "Утро или вечер",
        "onboarding_time": "Время чек-листа", "onboarding_goal": "Цель на год", "onboarding_goal_short": "Цель на недели",
        "onboarding_tasks": "Задания",
    }
    assert scenes["onboarding_prep"]["hero"]["label"] == "Первые шаги"
    assert scenes["onboarding_finish"]["hero"]["label"] == "Готово"
    assert views_of(scenes["onboarding_goal"], "goal")[0]["style"] == "bib"
    assert views_of(scenes["onboarding_goal_short"], "goal")[0]["style"] == "note"
    assert views_of(scenes["onboarding_timezone"], "timezone")[0]["detect"]
    [setup] = views_of(scenes["onboarding_tasks"], "setup")[:1]
    assert setup["state"] == "open" and setup["open"]["label"] == "Настроить задание" and setup["level"] == 1
    states = [view["state"] for view in views_of(scenes["onboarding_tasks"], "setup")]
    assert states == ["open", "closed", "closed"]
    second = [view["state"] for view in views_of(scenes["onboarding_tasks_next"], "setup")]
    assert second == ["done", "open", "closed"]
    assert views_of(scenes["onboarding_tasks_next"], "setup")[0]["summary"].startswith("4 раза в неделю")
    frequency = scenes["onboarding_frequency"]
    assert any(action["label"] == "4" for card in frequency["cards"] for action in card.get("actions", []))
    [open_setup] = [view for view in views_of(frequency, "setup") if view["state"] == "open"]
    assert open_setup["step"] == "frequency" and open_setup["target"] == 6 and open_setup["text"]
    [days_setup] = [view for view in views_of(scenes["onboarding_days"], "setup") if view["state"] == "open"]
    assert days_setup["step"] == "days" and days_setup["note"].startswith("Выберите") and "target" not in days_setup
    assert views_of(scenes["onboarding_prep"], "setup")[0]["step"] == "prep"
    [coupons] = views_of(scenes["onboarding_prep"], "coupons")
    assert coupons["items"][0]["done"] is False and coupons["items"][0]["action"]["label"] == "Сделано"
    assert coupons["items"][0]["points"] == 20
    finish = scenes["onboarding_finish"]
    [view] = views_of(finish, "finish")
    assert finish["hero"]["title"] == "Регистрация окончена!" and view["start"]["label"] == "Начать программу"
    assert len(view["plan"]) == 4 and view["plan"][-1]["emoji"] == "⏰"


async def test_study_is_idempotent_and_counters_follow_it(world, tmp_path, monkeypatch):
    uid = await create_user(world, levels={})
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        page = await open_page(client, headers, "library", "habits:0")
        assert page["hero"]["studied"] == 0
        action = study_action(page)
        first = await client.post(HABITS, headers=headers, json={"action": action["action"]})
        assert first.status_code == 200
        assert first.json()["hero"]["studied"] == 1
        studied = [view for view in views_of(first.json(), "material") if view["studied"]]
        assert len(studied) == 1
        again = await client.post(HABITS, headers=headers, json={"action": studied[0]["study"]["action"]})
        assert again.status_code == 200 and again.json()["hero"]["studied"] == 1
        assert (await client.post(HABITS, headers=headers, json={"action": action["action"]})).status_code == 409
        topics = {v["title"]: v for v in views_of(await open_page(client, headers, "library"), "topic")}
        assert topics["Привычки"]["studied"] == 1 and topics["Питание"]["studied"] == 0
    async with world.session_factory() as session:
        assert await content_progress.studied_total(session, uid) == 1
        assert await session.scalar(select(func.count()).select_from(ContentProgress)) == 1


async def test_study_service_is_idempotent_and_rejects_unready_items(world):
    uid = await create_user(world, levels={})
    async with world.session_factory.begin() as session:
        ready = await session.scalar(select(ContentItem).where(ContentItem.status == "ready").limit(1))
        waiting = await session.scalar(select(ContentItem).where(ContentItem.status == "preparing").limit(1))
        now = world.clock.now()
        assert await content_progress.mark_studied(session, uid, ready.id, now) is True
        assert await content_progress.mark_studied(session, uid, ready.id, now) is False
        with pytest.raises(content_progress.NotStudiable):
            await content_progress.mark_studied(session, uid, waiting.id, now)
        with pytest.raises(content_progress.NotStudiable):
            await content_progress.mark_studied(session, uid, 10**9, now)
        assert await content_progress.studied_ids(session, uid) == {ready.id}


async def test_new_levels_carry_difficulty_in_snapshot_and_fall_back_to_catalog(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    async with world.session_factory() as session:
        levels = (await session.scalars(select(Level).order_by(Level.direction_code, Level.position))).all()
        assert len(levels) == 26
        assert [level.difficulty for level in levels if level.direction_code == "sleep"] == DIFFICULTIES
        assert level_snapshot(levels[0])["difficulty"] == 1
        assert level_snapshot(next(l for l in levels if l.position == 8))["difficulty"] == 5
        from natrium.models import Assignment

        (assignment,) = (await session.scalars(select(Assignment).where(Assignment.user_id == uid))).all()
        assert assignment.level_snapshot["difficulty"] == 1
        infos = await level_infos(session)
        old = dict(assignment.level_snapshot)
        old.pop("difficulty")
        assignment.level_snapshot = old
        assert snapshot_difficulty(assignment, infos) == 1
        # Уровень каталога изменили позже: старый снимок без сложности берёт значение уровня.
        level = await session.get(Level, assignment.level_id)
        level.difficulty = 4
        await session.flush()
        infos = await level_infos(session)
        assert snapshot_difficulty(assignment, infos) == 4
        assignment.level_snapshot = {**old, "difficulty": 2}
        assert snapshot_difficulty(assignment, infos) == 2
        await session.rollback()


async def test_admin_edits_difficulty_with_validation(world):
    await setup(world, None)
    level = await get_level(world, "nutrition.protein")
    assert level.difficulty == 1
    result = await edit_level(world, "nutrition.protein", difficulty="4")
    assert result.changed and (await get_level(world, "nutrition.protein")).difficulty == 4
    for bad in ("0", "6", "", "abc", "2.5"):
        with pytest.raises(ValidationFailed) as error:
            await edit_level(world, "nutrition.protein", difficulty=bad)
        assert "difficulty" in error.value.errors
    assert (await get_level(world, "nutrition.protein")).difficulty == 4
    # Без поля в форме сложность не меняется.
    level = await get_level(world, "nutrition.protein")
    data = form(level)
    data.pop("difficulty")
    async with world.session_factory() as session:
        result = await update_level(session, level.id, data, level.updated_at)
        assert not result.changed and result.obj.difficulty == 4


async def test_seed_texts_say_not_ready_everywhere(world):
    for record in BOT_TEXTS:
        body = record["body"] if isinstance(record, dict) else record[2]
        assert "готовится" not in body and "готовятся" not in body, record
    async with world.session_factory() as session:
        texts = await load_texts(session, ["content.preparing", "content.deep_preparing"])
        assert texts["content.preparing"] == "⏳ ещё не готов: {title}"
        assert texts["content.deep_preparing"] == "Материал ещё не готов."


async def test_tips_for_unready_materials_say_not_ready(world):
    from natrium.models import Assignment, Direction

    uid = await setup(world, {"nutrition.vegetables": {}})
    async with world.session_factory() as session:
        assignment = await session.scalar(select(Assignment).where(Assignment.user_id == uid))
        direction = await session.get(Direction, "nutrition")
        tips = await render_tips(session, assignment, direction)
    assert "ещё не готов" in tips and "готовится" not in tips


async def test_study_progress_is_deleted_with_user_data_and_cascades(world):
    uid = await create_user(world, levels={})
    other = await create_user(world, telegram_id=778, levels={})
    async with world.session_factory.begin() as session:
        ready = await session.scalar(select(ContentItem).where(ContentItem.status == "ready").limit(1))
        for owner in (uid, other):
            await content_progress.mark_studied(session, owner, ready.id, world.clock.now())
    await world.command("/delete_data")
    keyboard = world.sends()[-1].reply_markup.inline_keyboard
    await world.press(keyboard[0][1].callback_data)
    async with world.session_factory() as session:
        rows = (await session.scalars(select(ContentProgress))).all()
    assert [row.user_id for row in rows] == [other]


async def test_0021_backfills_difficulty_and_renames_only_seed_texts(database_url, engine, session_factory):
    cfg = alembic_config(database_url)
    async with session_factory.begin() as session:
        await seed_catalog(session)
    await asyncio.to_thread(command.downgrade, cfg, "0020")
    try:
        async with engine.begin() as conn:
            assert not (await conn.execute(text(
                "SELECT 1 FROM information_schema.columns WHERE table_name = 'levels' AND column_name = 'difficulty'"
            ))).all()
            assert (await conn.execute(text("SELECT body FROM bot_texts WHERE key = 'content.preparing'"))
                    ).scalar_one() == "⏳ готовится: {title}"
            await conn.execute(text("UPDATE bot_texts SET body = 'Моя правка: готовится' WHERE key = 'content.deep_preparing'"))
            await conn.execute(text(
                "INSERT INTO levels (key, direction_code, position, tier, title, task_text, checklist_template, cadence, "
                "target_per_week, day_mode, plan_b_text, why_text) SELECT 'nutrition.extra', direction_code, 10, 'advanced', "
                "title, task_text, checklist_template, cadence, target_per_week, day_mode, plan_b_text, why_text "
                "FROM levels WHERE key = 'nutrition.vegetables'"
            ))
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
    async with engine.begin() as conn:
        rows = (await conn.execute(text("SELECT key, position, difficulty FROM levels"))).all()
        by_direction = {}
        for key, position, difficulty in rows:
            by_direction.setdefault(key.split(".")[0], {})[position] = difficulty
        for positions in by_direction.values():
            assert [positions[i] for i in range(1, 9)] == DIFFICULTIES
        assert by_direction["nutrition"][9] == by_direction["nutrition"][10] == 5
        assert by_direction["activity"][9] == 5
        bodies = dict((await conn.execute(text("SELECT key, body FROM bot_texts WHERE key LIKE 'content.%'"))).all())
        assert bodies["content.preparing"] == "⏳ ещё не готов: {title}"
        assert bodies["content.deep_preparing"] == "Моя правка: готовится"  # правка администратора не тронута
        snapshot = (await conn.execute(text(
            "SELECT seed_snapshot ->> 'body' FROM bot_texts WHERE key = 'content.preparing'"))).scalar_one()
        assert snapshot == "⏳ ещё не готов: {title}"
        with pytest.raises(Exception):
            await conn.execute(text("UPDATE levels SET difficulty = 6 WHERE key = 'nutrition.extra'"))


@pytest.mark.skipif(not os.environ.get("NATRIUM_WRITE_FIXTURES"), reason="фикстуры фронтенда пишутся по запросу")
async def test_write_frontend_fixtures(scenes):
    """Запуск: NATRIUM_WRITE_FIXTURES=1 pytest tests/test_miniapp_redesign.py -k fixtures."""
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for old in FIXTURES.glob("*.json"):
        old.unlink()
    for name, scene in scenes.items():
        if name.endswith("_before") or name in {"tasks_setup", "onboarding_params"}:
            continue
        (FIXTURES / f"{name}.json").write_text(
            json.dumps(scene, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8",
        )
