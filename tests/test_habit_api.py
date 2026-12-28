import asyncio
import hmac
import json
from datetime import time, timedelta
from urllib.parse import urlencode

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select

from natrium import diary_api
from natrium.diary_api import create_app
from natrium.models import Assignment, Level, UserEvent, UserProfile
from natrium.services import assignments, progression, schedule
from tests.factories import create_user

PATH = "/api/habits"
TOKEN = "12345:fake-test-token"


def authorization(telegram_id, at, token=TOKEN):
    fields = {
        "auth_date": str(int(at.timestamp())),
        "query_id": "test-query",
        "user": json.dumps({"id": telegram_id}),
    }
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
    fields["hash"] = hmac.digest(secret, check.encode(), "sha256").hex()
    return {"Authorization": f"tma {urlencode(fields)}"}


@pytest.fixture
async def habit_client(world, settings, clock, session_factory, tmp_path):
    app = create_app(tmp_path)
    app.state.settings = settings.model_copy(update={"bot_token": SecretStr(TOKEN)})
    app.state.clock = clock
    app.state.sessions = session_factory
    (tmp_path / "index.html").write_text("<title>Натриум</title>", encoding="utf-8")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


def actions(screen):
    return [action for card in screen["cards"] for action in card.get("actions", [])]


def action_named(screen, label):
    return next(action for action in actions(screen) if action["label"] == label)


def field(screen, kind):
    return next(card["field"] for card in screen["cards"] if card.get("field", {}).get("type") == kind)


async def screen_get(client, headers, **params):
    response = await client.get(PATH, headers=headers, params=params)
    assert response.status_code == 200, response.text
    screen = response.json()
    assert isinstance(screen["title"], str)
    for action in actions(screen):
        assert sum(key in action for key in ("page", "action", "url")) == 1
        if "url" in action:
            assert action["url"].startswith("https://")
    return screen


async def screen_post(client, headers, control, **values):
    response = await client.post(PATH, headers=headers, json={"action": control["action"], **values})
    assert response.status_code == 200, response.text
    return response.json()


async def test_habits_access_session_and_retired_http_routes(habit_client, world, clock, session_factory):
    uid = await create_user(world)
    await create_user(world, telegram_id=778, access_days=None)
    valid = authorization(777, clock.now())
    assert (await habit_client.get(PATH)).status_code == 401
    assert (await habit_client.get(PATH, headers=authorization(777, clock.now(), "wrong"))).status_code == 401
    assert (await habit_client.get(PATH, headers=authorization(778, clock.now()))).status_code == 403
    assert (await habit_client.get(PATH, headers=authorization(999, clock.now()))).status_code == 403
    assert (await habit_client.get(PATH, headers=valid)).headers["cache-control"] == "no-store"
    assert (await habit_client.get("/healthz")).status_code == 200
    assert (await habit_client.get("/")).status_code == 200
    assert (await habit_client.get("/api/diary", headers=valid)).status_code == 404
    assert (await habit_client.post("/api/timezone/detect", headers=valid, json={})).status_code == 404
    async with session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        profile.diary_sessions_revoked_at = clock.now()
    assert (await habit_client.get(PATH, headers=valid)).status_code == 401
    clock.advance(seconds=1)
    assert (await habit_client.get(PATH, headers=authorization(777, clock.now()))).status_code == 200
    assert (await habit_client.get(PATH, headers=authorization(777, clock.now() - timedelta(hours=2)))).status_code == 401


@pytest.mark.parametrize(("skew_after_lock", "status"), [(36, 200), (120, 200), (121, 401)])
async def test_post_rechecks_future_auth_date_under_lock(
    habit_client, world, clock, monkeypatch, skew_after_lock, status,
):
    await create_user(world, onboarded=False, levels={})
    initial_skew = min(skew_after_lock, 120)
    headers = authorization(777, clock.now() + timedelta(seconds=initial_skew))
    screen = await screen_get(habit_client, headers)
    control = field(screen, "timezone")
    lock_diary_session = diary_api.lock_diary_session

    async def lock_and_adjust_clock(ctx):
        profile = await lock_diary_session(ctx)
        clock.advance(seconds=initial_skew - skew_after_lock)
        return profile

    monkeypatch.setattr(diary_api, "lock_diary_session", lock_and_adjust_clock)
    response = await habit_client.post(
        PATH, headers=headers, json={"action": control["action"], "value": "Pacific/Honolulu"},
    )
    assert response.status_code == status, response.text


async def test_complete_onboarding_from_new_profile(habit_client, world, clock, session_factory):
    uid = await create_user(world, onboarded=False, levels={})
    headers = authorization(777, clock.now())
    screen = await screen_get(habit_client, headers, page="stats", target="month:2026-12")
    assert screen["page"] == "onboarding"
    assert "три привычки" in screen["subtitle"]
    assert "Ежедневный чек-лист будет приходить в Telegram" in screen["subtitle"]
    assert "местное время" in screen["subtitle"]
    control = field(screen, "timezone")
    assert not control.get("value")
    assert {"UTC", "Europe/Moscow", "Pacific/Honolulu"} <= set(control["options"])
    for zone in ("localtime", "posixrules", "Factory", "posix/Europe/Moscow", "right/UTC"):
        assert zone not in control["options"]
        bad = await habit_client.post(PATH, headers=headers, json={"action": control["action"], "value": zone})
        assert bad.status_code == 422 and isinstance(bad.json()["detail"], str)
    screen = await screen_post(habit_client, headers, control, value="Pacific/Honolulu")
    assert "subtitle" not in screen
    screen = await screen_post(habit_client, headers, action_named(screen, "Вечером за сегодня"))
    control = field(screen, "time")
    bad = await habit_client.post(PATH, headers=headers, json={"action": control["action"], "value": "08:30"})
    assert bad.status_code == 422
    screen = await screen_post(habit_client, headers, control, value="20:30")
    screen = await screen_post(habit_client, headers, field(screen, "text"), value="Выработать привычки")
    screen = await screen_post(habit_client, headers, action_named(screen, "Пропустить"))

    days = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
    answered_preparations = 0
    for _ in range(3):
        screen = await screen_post(habit_client, headers, action_named(screen, "Настроить задание"))
        labels = {a["label"] for a in actions(screen)}
        if "Выбрать" in labels:
            screen = await screen_post(habit_client, headers, action_named(screen, "Выбрать"))
        if any(a["label"].isdigit() for a in actions(screen)):
            candidate = max((a for a in actions(screen) if a["label"].isdigit()), key=lambda a: int(a["label"]))
            screen = await screen_post(habit_client, headers, candidate)
        for day in days:
            if any(a["label"] == "Подтвердить дни" for a in actions(screen)):
                break
            screen = await screen_post(habit_client, headers, action_named(screen, day))
        screen = await screen_post(habit_client, headers, action_named(screen, "Подтвердить дни"))
        if any(card.get("field", {}).get("type") == "time" for card in screen["cards"]):
            screen = await screen_post(habit_client, headers, field(screen, "time"), value="07:15")
        if any(a["label"] == "Сделано" for a in actions(screen)):
            screen = await screen_post(habit_client, headers, action_named(screen, "Сделано"))
            answered_preparations += 1

    assert screen["page"] == "home"
    assert (await screen_get(habit_client, headers, page="onboarding"))["page"] == "home"
    async with session_factory() as session:
        profile = await session.get(UserProfile, uid)
        assert profile.onboarding_step == "done"
        assert profile.onboarding_completed_at == clock.now()
        assert profile.goal_long == "Выработать привычки"
        assert profile.goal_short is None
        assert profile.wake_window_start == time(7, 15)
        assert profile.program_start_date == schedule.first_report_date(
            clock.now(), schedule.EVENING, time(20, 30), "Pacific/Honolulu",
        )
        assert len(await assignments.active_assignments(session, uid)) == 3
        assert (await session.scalar(select(func.count()).where(
            UserEvent.user_id == uid, UserEvent.kind == "prep_step_done",
        ))) == answered_preparations


async def test_onboarding_back_returns_to_previous_step_keeping_saved_values(
    habit_client, world, clock, session_factory,
):
    uid = await create_user(world, onboarded=False, levels={})
    headers = authorization(777, clock.now())
    screen = await screen_get(habit_client, headers)
    assert "back" not in screen["hero"]
    screen = await screen_post(habit_client, headers, field(screen, "timezone"), value="Pacific/Honolulu")
    assert screen["hero"]["label"] == "Утро или вечер"
    first_back = screen["hero"]["back"]
    assert first_back["label"] == "Назад"
    screen = await screen_post(habit_client, headers, action_named(screen, "Вечером за сегодня"))
    assert screen["hero"]["label"] == "Время чек-листа"
    stale = first_back
    back = screen["hero"]["back"]
    screen = await screen_post(habit_client, headers, back)
    assert screen["hero"]["label"] == "Утро или вечер"
    assert screen["cards"][0]["view"]["value"] == "evening"
    async with session_factory() as session:
        profile = await session.get(UserProfile, uid)
        assert profile.checklist_mode == schedule.EVENING
        assert profile.timezone == "Pacific/Honolulu"
    screen = await screen_post(habit_client, headers, action_named(screen, "Утром за вчера"))
    time_view = screen["cards"][0]["view"]
    assert (time_view["from"], time_view["to"], time_view["value"]) == ("03:00", "13:59", "08:30")
    stale_back = screen["hero"]["back"]
    screen = await screen_post(habit_client, headers, field(screen, "time"), value="08:30")
    assert screen["hero"]["label"] == "Цель на год"
    assert screen["hero"]["back"]["label"] == "Назад"
    async with session_factory() as session:
        profile = await session.get(UserProfile, uid)
        assert profile.checklist_mode == schedule.MORNING
        assert profile.checklist_time == time(8, 30)
    for old in (stale_back, stale):
        response = await habit_client.post(PATH, headers=headers, json={"action": old["action"]})
        assert response.status_code == 409, response.text
    screen = await screen_post(habit_client, headers, screen["hero"]["back"])
    assert screen["hero"]["label"] == "Время чек-листа"
    assert screen["cards"][0]["view"]["value"] == "08:30"
    async with session_factory() as session:
        profile = await session.get(UserProfile, uid)
        assert profile.checklist_time == time(8, 30)
        assert profile.onboarding_step == "time"


async def test_onboarding_hero_back_only_on_steps_with_previous_profile_step(
    habit_client, world, clock, session_factory,
):
    uid = await create_user(world, onboarded=False, levels={})
    headers = authorization(777, clock.now())
    for step, has_back in (("timezone", False), ("mode", True), ("time", True), ("goal_long", True),
                           ("goal_short", True), ("tasks", False)):
        async with session_factory.begin() as session:
            (await session.get(UserProfile, uid)).onboarding_step = step
        hero = (await screen_get(habit_client, headers))["hero"]
        assert ("back" in hero) is has_back, step


async def test_existing_onboarding_day_choice_cannot_be_replayed_or_used_by_other_user(
    habit_client, world, clock, session_factory,
):
    uid = await create_user(world, onboarded=False, levels={})
    await create_user(world, telegram_id=778, onboarded=False, levels={})
    async with session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        profile.onboarding_step = "tasks"
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        draft = await assignments.create_setup_assignment(session, uid, level)
        await assignments.choose_frequency(session, draft, assignments.frequency_options(draft)[0])
        draft_id = draft.id
    headers = authorization(777, clock.now())
    screen = await screen_get(habit_client, headers, page="library")
    button = action_named(screen, "Пн")
    body = {"action": button["action"]}
    forged = await habit_client.post(PATH, headers=authorization(778, clock.now()), json=body)
    assert forged.status_code == 409
    unused = await habit_client.post(PATH, headers=headers, json={**body, "value": "Подмена"})
    assert unused.status_code == 422
    first, second = await asyncio.gather(
        habit_client.post(PATH, headers=headers, json=body),
        habit_client.post(PATH, headers=headers, json=body),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    fresh = first.json() if first.status_code == 200 else second.json()
    assert action_named(fresh, "Пн")["selected"] is True
    fresh = await screen_post(habit_client, headers, action_named(fresh, "Пн"))
    assert action_named(fresh, "Пн")["selected"] is False
    stale = await habit_client.post(PATH, headers=headers, json=body)
    assert stale.status_code == 409 and isinstance(stale.json()["detail"], str)
    async with session_factory() as session:
        assert (await session.get(Assignment, draft_id)).planned_weekdays == []


async def test_dashboard_calendar_library_and_settings_use_persisted_state(habit_client, world, clock, session_factory):
    uid = await create_user(world)
    headers = authorization(777, clock.now())
    for page in ("home", "tasks", "settings", "stats", "path", "achievements", "library"):
        assert (await screen_get(habit_client, headers, page=page))["page"] == page
    stats_screen = await screen_get(habit_client, headers, page="stats")
    calendar = action_named(stats_screen, "Календарь")
    month = await screen_get(habit_client, headers, page=calendar["page"], target=calendar["target"])
    grid, legend = month["cards"]
    assert grid["title"] == "Декабрь 2026"
    assert "text" not in grid
    weeks = grid["calendar"]["weeks"]
    assert len(weeks) == 5
    assert all(len(week) == 7 for week in weeks)
    assert weeks[0][0] is None
    assert weeks[-1][-3:] == [None, None, None]
    assert [cell["day"] for week in weeks for cell in week if cell is not None] == list(range(1, 32))
    assert weeks[0][1] == {"day": 1, "symbol": "▫️", "label": "Нет чек-листа"}
    assert legend["title"] == "Легенда" and "▫️ нет чек-листа" in legend["text"]
    assert action_named(month, "К статистике")["page"] == "stats"
    library = await screen_get(habit_client, headers, page="library")
    topic = action_named(library, "Питание")
    assert (await screen_get(habit_client, headers, page=topic["page"], target=topic["target"]))["title"] == "Питание"
    settings = await screen_get(habit_client, headers, page="settings")
    evening = action_named(settings, "Вечером за сегодня")
    settings = await screen_get(habit_client, headers, page=evening["page"], target=evening["target"])
    await screen_post(habit_client, headers, field(settings, "time"), value="21:00")
    settings = await screen_get(habit_client, headers, page="settings")
    long_goal = next(card["field"] for card in settings["cards"] if card.get("field", {}).get("label") == "Долгосрочная цель")
    await screen_post(habit_client, headers, long_goal, value="Новая цель")
    async with session_factory() as session:
        profile = await session.get(UserProfile, uid)
        assert profile.checklist_mode == schedule.EVENING
        assert profile.checklist_time == time(21)
        assert profile.goal_long == "Новая цель"


async def test_tasks_configures_pending_level_through_existing_progression(
    habit_client, world, clock, session_factory,
):
    uid = await create_user(world)
    async with session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.meal_prep"))
        a = await assignments.create_next_assignment(session, uid, level)
        assignment_id = a.id
    headers = authorization(777, clock.now())
    screen = await screen_get(habit_client, headers, page="tasks")
    setup = action_named(screen, "Настроить задание")
    screen = await screen_get(habit_client, headers, page=setup["page"], target=setup["target"])
    screen = await screen_post(habit_client, headers, action_named(screen, "1"))
    screen = await screen_post(habit_client, headers, action_named(screen, "Пн"))
    screen = await screen_post(habit_client, headers, action_named(screen, "Подтвердить дни"))
    prep = action_named(screen, "Пропустить")
    screen = await screen_post(habit_client, headers, prep)
    assert screen["page"] == "tasks"
    assert "недели 1" in screen["notice"]
    assert (await screen_get(habit_client, headers, page=setup["page"], target=setup["target"]))["cards"]
    assert (await habit_client.post(PATH, headers=headers, json={"action": prep["action"]})).status_code == 409
    async with session_factory() as session:
        next_level = await session.get(Assignment, assignment_id)
        assert next_level.status == "scheduled"
        assert next_level.starts_program_week == 1
        active = await assignments.active_assignments(session, uid)
        assert next(a for a in active if a.direction_code == "nutrition").level_snapshot["key"] == "nutrition.vegetables"


async def test_all_days_setup_action_is_atomic_and_versioned(habit_client, world, clock, session_factory):
    uid = await create_user(world, onboarded=False, levels={})
    await create_user(world, telegram_id=778, onboarded=False, levels={})
    async with session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        profile.onboarding_step = "tasks"
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        draft = await assignments.create_setup_assignment(session, uid, level)
        await assignments.choose_frequency(session, draft, 4)
        draft_id = draft.id
    headers = authorization(777, clock.now())
    screen = await screen_get(habit_client, headers, page="library")
    button = action_named(screen, "Все дни")
    assert button["selected"] is False
    body = {"action": button["action"]}
    forged = await habit_client.post(PATH, headers=authorization(778, clock.now()), json=body)
    assert forged.status_code == 409
    first, second = await asyncio.gather(
        habit_client.post(PATH, headers=headers, json=body),
        habit_client.post(PATH, headers=headers, json=body),
    )
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    fresh = first.json() if first.status_code == 200 else second.json()
    assert action_named(fresh, "Все дни")["selected"] is True
    assert all(action_named(fresh, day)["selected"] for day in ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"))
    async with session_factory() as session:
        draft = await session.get(Assignment, draft_id)
        assert draft.planned_weekdays == list(range(7))
        assert draft.personal_per_week == 4 and draft.setup_step == "days"
    fresh = await screen_post(habit_client, headers, action_named(fresh, "Все дни"))
    assert action_named(fresh, "Все дни")["selected"] is False
    assert not any(action_named(fresh, day)["selected"] for day in ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"))
    async with session_factory() as session:
        assert (await session.get(Assignment, draft_id)).planned_weekdays == []
    fresh = await screen_post(habit_client, headers, action_named(fresh, "Все дни"))
    assert action_named(fresh, "Все дни")["selected"] is True
    fresh = await screen_post(habit_client, headers, action_named(fresh, "Вс"))
    assert action_named(fresh, "Все дни")["selected"] is False
    assert action_named(fresh, "Вс")["selected"] is False
    await screen_post(habit_client, headers, action_named(fresh, "Подтвердить дни"))
    async with session_factory() as session:
        draft = await session.get(Assignment, draft_id)
        assert draft.planned_weekdays == list(range(6))
        assert draft.personal_per_week == 4


async def test_all_days_hidden_for_weekly_exact_count(habit_client, world, clock, session_factory):
    uid = await create_user(world, levels={})
    async with session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "activity.strength_mini"))
        draft = await assignments.create_setup_assignment(session, uid, level)
        assert draft.setup_step == "days" and draft.target_per_week == 1
        draft_id = draft.id
    screen = await screen_get(
        habit_client, authorization(777, clock.now()), page="tasks", target=f"setup:{draft_id}",
    )
    assert not any(action["label"] == "Все дни" for action in actions(screen))
    assert action_named(screen, "Пн")["selected"] is False


async def test_409_with_its_own_text_is_marked_explain(habit_client, world, clock, session_factory):
    uid = await create_user(world, onboarded=False, levels={})
    async with session_factory.begin() as session:
        (await session.get(UserProfile, uid)).onboarding_step = "bogus"
    response = await habit_client.get(PATH, headers=authorization(777, clock.now()))
    assert response.status_code == 409
    assert response.json()["explain"] is True


async def test_prep_step_and_week_close_in_parallel_do_not_deadlock(
    habit_client, world, clock, session_factory, monkeypatch,
):
    """Запрос приложения берёт профиль первым, поэтому шаг подготовки не встречается с закрытием недели."""
    uid = await create_user(world)
    async with session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.meal_prep"))
        a = await assignments.create_next_assignment(session, uid, level)
        await assignments.choose_frequency(session, a, 1)
        await assignments.toggle_day(session, a, 0)
        await assignments.confirm_days(session, a)
        target = f"setup:{a.id}"
    headers = authorization(777, clock.now())
    screen = await screen_get(habit_client, headers, page="tasks", target=target)
    started, original = asyncio.Event(), assignments.answer_prep_step

    async def slow_answer(*args, **kwargs):
        started.set()
        await asyncio.sleep(0.3)  # за это время закрытие недели успевает встать в очередь за блокировкой
        return await original(*args, **kwargs)

    monkeypatch.setattr(assignments, "answer_prep_step", slow_answer)

    async def close_weeks():
        await started.wait()
        async with session_factory.begin() as session:
            await progression.close_due_weeks_detailed(session, uid, clock.now())

    async with asyncio.timeout(20):
        await asyncio.gather(screen_post(habit_client, headers, action_named(screen, "Сделано")), close_weeks())
    async with session_factory() as session:
        assert (await session.get(Assignment, a.id)).status == "scheduled"
        assert await session.scalar(select(func.count()).select_from(UserEvent).where(
            UserEvent.user_id == uid, UserEvent.kind == "prep_step_done")) == 1
