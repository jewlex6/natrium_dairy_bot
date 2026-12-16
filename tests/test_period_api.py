"""Границы доступа для уже открытого Mini App."""

from datetime import timedelta

from sqlalchemy import select

from natrium.models import AccessPeriod, UserProfile
from natrium.services.access import grant_access
from natrium.services.schedule import MORNING
from tests.factories import create_user
from tests.factories import HABITS, authorization, field, habit_client, open_page, submit


async def test_open_mini_app_rechecks_period_and_preserves_settings(world, clock, session_factory, tmp_path, monkeypatch):
    user_id = await create_user(world, tz="Pacific/Honolulu", levels={})
    headers = authorization(777, clock.now())
    ends_at = clock.now() + timedelta(minutes=2)
    async with session_factory.begin() as session:
        period = await session.scalar(select(AccessPeriod).where(AccessPeriod.user_id == user_id))
        period.ends_at = ends_at

    async with habit_client(world, tmp_path, monkeypatch) as client:
        clock.set(ends_at - timedelta(seconds=1))
        settings = await open_page(client, headers, "settings", MORNING)
        await submit(client, headers, settings, value="07:30")
        settings = await open_page(client, headers, "settings", MORNING)
        edit = {"action": field(settings)["action"], "value": "08:00"}

        clock.set(ends_at)
        denied = await client.get(HABITS, headers=headers)
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"
        assert (await client.post(HABITS, headers=headers, json=edit)).status_code == 403
        clock.advance(seconds=1)
        assert (await client.get(HABITS, headers=headers)).status_code == 403

        async with session_factory.begin() as session:
            await grant_access(session, user_id=user_id, request_key="period-api-renewal", now=clock.now(), days=1)
        resumed = await open_page(client, headers, "settings", MORNING)
        assert field(resumed)["value"] == "07:30"

        async with session_factory.begin() as session:
            profile = await session.get(UserProfile, user_id)
            profile.diary_sessions_revoked_at = clock.now()
        assert (await client.get(HABITS, headers=headers)).status_code == 401
        assert (await client.post(HABITS, headers=headers, json=edit)).status_code == 401
        clock.advance(seconds=1)
        fresh = await open_page(client, authorization(777, clock.now()), "settings", MORNING)
        assert field(fresh)["value"] == "07:30"
