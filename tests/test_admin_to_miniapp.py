"""Сквозная связь: сохранил в админке — ученик получил в Mini App. Обе части ходят по HTTP в одну базу."""

from sqlalchemy import select

from natrium.bot.challenge_view import build_challenges_message
from natrium.models import Assignment
from natrium.services.challenges import complete_challenge
from natrium.services.progression import latest_week
from natrium.services.rewards import rewards_overview
from tests.test_admin_challenges import form_of as challenge_form
from tests.test_admin_survey import current, home_cards, post
from tests.test_admin_texts import form_of, save
from tests.test_admin_catalog import get_level
from tests.test_admin_web import app, client, level_form_data, login  # noqa: F401
from tests.test_habit_api import authorization, habit_client, screen_get  # noqa: F401
from tests.test_level_editor import LEVEL, card, material_form
from tests.test_progression import play, setup
from tests.test_survey_form import open_survey


async def test_admin_changes_reach_student(world, client, habit_client, clock, session_factory):
    uid = await setup(world, None)
    await open_survey(world, uid)
    async with session_factory() as s:
        task_id = await s.scalar(select(Assignment.id).where(
            Assignment.user_id == uid, Assignment.direction_code == "nutrition", Assignment.status == "active"))
    headers = authorization(777, clock.now())

    async def student(page: str, target: str | None = None) -> dict:
        return await screen_get(habit_client, headers, page=page, **({"target": target} if target else {}))

    async def task() -> dict:
        rows = [c["view"] for c in (await student("tasks"))["cards"] if c.get("view", {}).get("type") == "task"]
        return next(row for row in rows if row["title"] in ("Овощи по-новому", level.title))

    csrf = await login(client)
    level = await get_level(world, LEVEL)
    old = await task()
    assert old["title"] == level.title and not home_cards(await student("home"))

    # Уровень: название и описание — сразу, частота — со следующей программной недели.
    url = f"/catalog/levels/{level.id}"
    data = await level_form_data(client, level, csrf, title="Овощи по-новому", task_text="Две горсти в обед",
                           target_per_week=str(level.target_per_week - 1))
    assert (await client.post(url, data=data)).status_code == 303
    new = await task()
    assert new["title"] == "Овощи по-новому" and new["week_total"] == old["week_total"]
    screen = await student("tasks", f"card:{task_id}")
    assert card(screen, "task_what")["text"] == "Две горсти в обед"

    # Материал уровня.
    level = await get_level(world, LEVEL)
    created = await client.post(f"/catalog/content/shelf/level-{level.id}", data=await material_form(client, level, csrf, title="Свежая памятка"))
    assert created.status_code == 200, created.text
    assert "Свежая памятка" in str(await student("tasks", f"card:{task_id}"))

    # Опрос: включён показ, изменён вопрос.
    state = await current(world)
    state["show_in_app"] = True
    state["questions"][0]["text"] = "Как тебе этап?"
    assert (await post(client, csrf, state)).status_code == 303
    assert "Как тебе этап?" in str(home_cards(await student("home")))

    # Подпись интерфейса.
    form = await form_of(client, "home")
    assert (await save(client, "home", form, **{"body:app__home__checklist": "План на день"})).status_code == 303
    assert (await student("home"))["texts"] == {"app.home.checklist": "План на день"}


async def test_challenge_from_admin_reaches_app_and_bot(world, client, habit_client, clock, session_factory):
    uid = await setup(world, None)
    await play(world, uid, 1, {}, days=1, close=False)
    async with session_factory() as s:
        level_id = await s.scalar(select(Assignment.level_id).where(
            Assignment.user_id == uid, Assignment.direction_code == "nutrition", Assignment.status == "active"))
        week = await latest_week(s, uid)
        start = await s.scalar(select(Assignment.starts_program_week).where(
            Assignment.user_id == uid, Assignment.direction_code == "nutrition", Assignment.status == "active"))
    place = (week - start) % 2 + 1
    headers = authorization(777, clock.now())

    async def row() -> dict:
        screen = await screen_get(habit_client, headers, page="home")
        view = next(c["view"] for c in screen["cards"] if c.get("view", {}).get("type") == "challenges")
        return next(r for r in view["rows"] if r["code"] == "nutrition")

    await login(client)
    form = await challenge_form(client) | {
        f"on:{level_id}:{place}": "1", f"text:{level_id}:{place}": "Две горсти в обед",
        f"points:{level_id}:{place}": "120",
    }
    assert (await client.post("/catalog/challenges?direction=nutrition", data=form)).status_code == 303
    shown = await row()
    assert (shown["text"], shown["points"]) == ("Две горсти в обед", 120)
    async with session_factory() as s:
        text, _markup = await build_challenges_message(s, uid, week)
    assert "Две горсти в обед" in text and "120" in text

    async with session_factory() as s:
        before = (await rewards_overview(s, uid)).available_points
    async with session_factory.begin() as s:
        assert (await complete_challenge(s, uid, week, "nutrition", clock.now())).status == "ok"
    async with session_factory() as s:
        assert (await rewards_overview(s, uid)).available_points == before + 120
    assert (await row())["completed"]
