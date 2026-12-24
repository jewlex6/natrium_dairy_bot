import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from natrium.models import NutritionGoalVersion
from natrium.services import diary
from natrium.services.diary import get_goals, save_goals
from natrium.services.nutrition.calculator import calculate_targets
from natrium.services.nutrition.profile import Profile
from tests.factories import create_user
from tests.factories import HABITS, authorization, habit_client
from tests.factories import GOALS, PROFILE


async def test_authentication_and_access(world, clock, tmp_path, monkeypatch):
    await create_user(world, levels={})
    await create_user(world, telegram_id=778, levels={}, access_days=None)
    valid = authorization(777, clock.now())
    header = valid["Authorization"]
    async with habit_client(world, tmp_path, monkeypatch) as client:
        for headers in (
            {}, {"Authorization": header + "&user=%7B%22id%22%3A778%7D"},
            [("Authorization", header), ("Authorization", header)],
            authorization(777, clock.now(), token="wrong"),
            authorization(777, clock.now() - timedelta(hours=1, seconds=1)),
            authorization(777, clock.now() + timedelta(seconds=121)),
            {"Authorization": header.replace("777", "778")},
        ):
            assert (await client.get(HABITS, headers=headers)).status_code == 401
        for telegram_id in (778, 779):
            response = await client.get(HABITS, headers=authorization(telegram_id, clock.now()))
            assert response.status_code == 403
        response = await client.get(HABITS, headers=valid)
        assert response.json()["page"] == "home"
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("seconds", [31, 36, 120])
async def test_authentication_accepts_bounded_future_auth_date(world, clock, tmp_path, monkeypatch, seconds):
    await create_user(world, levels={})
    headers = authorization(777, clock.now() + timedelta(seconds=seconds))
    async with habit_client(world, tmp_path, monkeypatch) as client:
        assert (await client.get(HABITS, headers=headers)).status_code == 200


async def test_retired_endpoints_return_404_for_authorized_user(world, clock, tmp_path, monkeypatch):
    await create_user(world, levels={})
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, clock.now())
        entry = "00000000-0000-4000-8000-000000000000"
        for method, path in (
            ("GET", "diary"), ("GET", "diary/history"), ("PUT", f"diary/entries/{entry}"), ("DELETE", f"diary/entries/{entry}"),
            ("POST", "diary/analyze"), ("GET", "diary/profile"), ("PUT", "diary/goals"),
            ("POST", "diary/goals/preview"), ("POST", "diary/goals/confirm"),
            ("GET", "diary/calendar"), ("GET", "diary/report"), ("PUT", "diary/report-settings"),
            ("POST", "diary/activity"), ("POST", "diary/drafts"),
            ("POST", f"diary/drafts/{entry}/corrections"), ("POST", "diary/dishes"),
            ("POST", "timezone/detect"),
        ):
            response = await client.request(method, "/api/" + path, headers=headers)
            assert response.status_code == 404, (method, path, response.text)
            assert response.headers["cache-control"] == "no-store"


async def test_static_routes_exclude_admin_and_docs(world, tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "main.js").write_text("console.log('test');")
    (tmp_path / "index.html").write_text("<title>Привычки</title>")
    async with habit_client(world, tmp_path, monkeypatch) as client:
        assert "Привычки" in (await client.get("/")).text
        assert (await client.head("/")).status_code == 200
        assert (await client.get("/assets/main.js")).status_code == 200
        for path in ("/admin", "/users", "/docs", "/redoc", "/openapi.json", "/api/unknown", "/.env"):
            assert (await client.get(path)).status_code == 404


async def test_public_goal_adapters_support_legacy_calls_and_serialize_writes(
    world, session_factory, clock, monkeypatch,
):
    monkeypatch.setattr(diary, "SystemClock", lambda: clock)
    goals = diary.Goals.model_validate(GOALS)
    user_id = await create_user(world, tz='Pacific/Honolulu', levels={})
    async with session_factory() as session:
        assert await get_goals(session, user_id) is None

    async def write(use_now: bool):
        async with session_factory.begin() as session:
            if use_now:
                return await save_goals(session, user_id, goals, now=clock.now())
            return await save_goals(session, user_id, goals)

    assert await asyncio.gather(write(False), write(True)) == [goals, goals]
    async with session_factory() as session:
        assert (await get_goals(session, user_id)).model_dump() == GOALS
        assert await get_goals(session, user_id, now=clock.now() - timedelta(days=1)) is None
        rows = (await session.scalars(
            select(NutritionGoalVersion).where(NutritionGoalVersion.user_id == user_id)
            .order_by(NutritionGoalVersion.version)
        )).all()
        assert [(row.version, row.effective_date.isoformat(), row.source) for row in rows] == [
            (1, "2026-12-07", "manual"), (2, "2026-12-07", "manual"),
        ]


@pytest.mark.parametrize(("changes", "expected", "pal"), [
    (
        {"height_cm": 180, "weight_kg": 80, "workouts_per_week": 0, "workout_minutes": 0},
        {"kcal": 2490, "protein": 160, "fat": 69, "carbs": 307},
        1.4,
    ),
    (
        {"height_cm": 180, "weight_kg": 80, "workout_minutes": 45},
        {"kcal": 2650, "protein": 160, "fat": 74, "carbs": 336},
        1.49,
    ),
    (
        {"age": 19, "steps": "low", "workouts_per_week": 0, "workout_minutes": 0},
        {"kcal": 2200, "protein": 156, "fat": 61, "carbs": 257},
        1.2,
    ),
    (
        {"steps": "high", "workouts_per_week": 7, "workout_minutes": 100},
        {"kcal": 3200, "protein": 156, "fat": 89, "carbs": 444},
        1.8,
    ),
])
def test_ambal_average_uses_step_base_and_capped_training_volume(changes, expected, pal):
    goals, activity = calculate_targets(Profile.model_validate({**PROFILE, **changes}))
    assert goals == expected
    assert float(activity) == pal
