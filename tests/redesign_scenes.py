"""Сцены Mini App для тестов контракта и для JSON-фикстур фронтенда (docs/design/redesign/fixtures).

Сцена — реальный ответ `GET /api/habits` на заранее подготовленном состоянии. Состояние строится фабриками тестов:
пользователь на третьей неделе (чек-пойнт питания пройден, ждёт настройки новый уровень, остальные задания в работе),
открытый чек-лист, изученные материалы и второй пользователь, который проходит онбординг шаг за шагом.
"""

from datetime import time

from tests.factories import HABITS, actions, authorization, mark, open_page, submit
from tests.test_progression import play, setup, week_start

MORNING_TIME = time(8, 30)


def study_action(page):
    """Действие `study` первого ещё не изученного материала на экране."""
    for card in page["cards"]:
        view = card.get("view") or {}
        if view.get("type") == "material" and view.get("study") and not view["studied"]:
            return view["study"]
    return None


async def program_scenes(world, client) -> dict[str, dict]:
    """Экраны пользователя после онбординга."""
    from tests.factories import slot_of
    from natrium.services.schedule import MORNING

    uid = await setup(world, {
        "nutrition.vegetables": {}, "sleep.wake_window_2h": {"params": {"wake_window_start": time(7, 0)}},
        "activity.walk_20": {"prep_done": True},
    })
    await play(world, uid, 1, {"nutrition": 6, "sleep": 6, "activity": 6})
    await play(world, uid, 2, {"nutrition": 6, "sleep": 3, "activity": 3})
    await world.tick(slot_of(week_start(3), MORNING, MORNING_TIME))
    [*_, checklist] = await world.checklists(uid)
    first, *_ = await world.lines(checklist.id)
    await mark(world, uid, first.id, "d")
    headers = authorization(777, world.clock.now())

    scenes: dict[str, dict] = {}

    async def grab(name, page, target=None):
        scenes[name] = await open_page(client, headers, page, target)
        return scenes[name]

    await grab("home", "home")
    tasks = await grab("tasks", "tasks")
    for action in actions(tasks):
        if (action.get("target") or "").startswith("card:"):
            direction = (await open_page(client, headers, "tasks", action["target"]))["hero"]["direction"]
            name = {"Питание": "nutrition", "Сон": "sleep", "Активность": "activity"}[direction]
            await grab(f"tasks_card_{name}", "tasks", action["target"])
    pending = next(a for a in actions(tasks) if (a.get("target") or "").startswith("setup:"))
    await grab("tasks_setup", "tasks", pending["target"])
    await grab("stats", "stats")
    await grab("stats_calendar", "stats", f"month:{world.clock.now().year:04d}-{world.clock.now().month:02d}")
    await grab("path", "path")
    for code in ("nutrition", "sleep", "activity"):
        await grab(f"path_{code}", "path", code)
    await grab("achievements", "achievements")
    await grab("settings", "settings")

    await grab("library_before", "library")
    for _ in range(2):  # изучаем два материала: действие подписано на каждый экран заново
        topic = await open_page(client, headers, "library", "nutrition:0")
        response = await client.post(HABITS, headers=headers, json={"action": study_action(topic)["action"]})
        assert response.status_code == 200, response.text
    await grab("library", "library")
    for code in ("nutrition", "sleep", "activity", "habits"):
        await grab(f"library_{code}_0", "library", f"{code}:0")
    await grab("library_nutrition_0_podcast", "library", "nutrition:0:podcast")
    shelf = await open_page(client, headers, "library", "nutrition:0")
    level = next(a["target"] for a in actions(shelf) if a.get("target", "").startswith("nutrition:lv:"))
    await grab("library_nutrition_level", "library", level)
    return scenes


async def onboarding_scenes(world, client) -> dict[str, dict]:
    """Шаги онбординга второго пользователя: от часового пояса до финала."""
    from tests.factories import create_user, msk

    world.clock.set(msk(2026, 12, 8, 12))
    await create_user(world, telegram_id=778, levels={}, onboarded=False, access_days=300)
    headers = authorization(778, world.clock.now())
    scenes: dict[str, dict] = {}
    data = await open_page(client, headers, "onboarding")
    scenes["onboarding_timezone"] = data
    data = await submit(client, headers, data, value="Europe/Moscow")
    scenes["onboarding_mode"] = data
    data = await submit(client, headers, data, label="Утром за вчера")
    scenes["onboarding_time"] = data
    data = await submit(client, headers, data, value="08:30")
    scenes["onboarding_goal"] = data
    data = await submit(client, headers, data, value="Пробежать 10 км и высыпаться")
    scenes["onboarding_goal_short"] = data
    data = await submit(client, headers, data, label="Пропустить")
    scenes["onboarding_tasks"] = data
    for index, (frequency, days) in enumerate((
        ("4", ("Пн", "Вт", "Ср", "Чт")), ("3", ("Вт", "Чт", "Сб")), ("3", ("Пн", "Ср", "Пт")),
    )):
        data = await submit(client, headers, data, label="Настроить задание")
        if index == 0:
            scenes["onboarding_frequency"] = data
        data = await submit(client, headers, data, label=frequency)
        for day in days:
            data = await submit(client, headers, data, label=day)
        if index == 0:
            scenes["onboarding_days"] = data
        data = await submit(client, headers, data, label="Подтвердить дни")
        if any(card.get("field", {}).get("type") == "time" for card in data["cards"]):
            if index == 1:
                scenes["onboarding_params"] = data
            data = await submit(client, headers, data, value="07:00")
        if index == 0:
            scenes["onboarding_prep"] = data
        data = await submit(client, headers, data, label="Сделано" if index == 0 else "Пропустить")
        if index == 0:
            scenes["onboarding_tasks_next"] = data
    assert data["page"] == "home"

    # Финальный шаг: все задания настроены, остаётся нажать «Начать программу».
    await create_user(world, telegram_id=779, onboarded=False, access_days=300)
    async with world.session_factory.begin() as session:
        from natrium.models import TelegramUser, UserProfile
        from sqlalchemy import select

        user_id = await session.scalar(select(TelegramUser.id).where(TelegramUser.telegram_id == 779))
        (await session.get(UserProfile, user_id)).onboarding_step = "tasks"
    scenes["onboarding_finish"] = await open_page(client, authorization(779, world.clock.now()), "onboarding")
    return scenes
