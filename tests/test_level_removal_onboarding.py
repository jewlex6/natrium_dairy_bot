"""Regression checks for in-progress onboarding when its first level is archived."""
from sqlalchemy import select

from natrium.bot.handlers import onboarding
from natrium.models import Assignment, Level, TelegramUser, UserProfile
from natrium.services import assignments as asg
from tests.factories import authorization, create_user, habit_client, open_page, submit


async def _draft_with_choices(world, uid):
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        draft = await asg.create_setup_assignment(session, uid, level)
        await asg.choose_frequency(session, draft, asg.frequency_options(draft)[0])
        await asg.toggle_day(session, draft, 0)
        return draft.id, level.id, dict(draft.level_snapshot), draft.target_per_week, list(draft.planned_weekdays)


async def test_telegram_continue_tasks_resumes_archived_setup_without_replacement(world, monkeypatch):
    uid = await create_user(world, onboarded=False, levels={})
    aid, level_id, snapshot, frequency, days = await _draft_with_choices(world, uid)
    async with world.session_factory.begin() as session:
        (await session.get(UserProfile, uid)).onboarding_step = "tasks"
        (await session.get(Level, level_id)).is_active = False

    shown = []

    async def capture_card(_ctx, assignment):
        shown.append((assignment.id, assignment.level_id, dict(assignment.level_snapshot), assignment.setup_step))

    monkeypatch.setattr(onboarding, "present_card", capture_card)
    async with world.session_factory() as session:
        user = await session.get(TelegramUser, uid)
        profile = await session.get(UserProfile, uid)
        ctx = onboarding.Ctx(world.bot, session, user, profile, user.telegram_id, world.clock.now(), world.settings)
        await onboarding.continue_tasks(ctx)

    assert shown == [(aid, level_id, snapshot, "days")]
    async with world.session_factory() as session:
        draft = await session.get(Assignment, aid)
        assert draft.level_id == level_id and draft.level_snapshot == snapshot
        assert draft.setup_step == "days" and draft.target_per_week == frequency
        assert draft.planned_weekdays == days
        assert await session.scalar(select(Assignment.id).where(
            Assignment.user_id == uid, Assignment.direction_code == "nutrition", Assignment.status == "setup"
        )) == aid


async def test_miniapp_continues_and_confirms_archived_level_setup(world, tmp_path, monkeypatch):
    uid = await create_user(world, onboarded=False, levels={})
    aid, level_id, snapshot, frequency, days = await _draft_with_choices(world, uid)
    async with world.session_factory.begin() as session:
        (await session.get(UserProfile, uid)).onboarding_step = "tasks"
        (await session.get(Level, level_id)).is_active = False

    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        screen = await open_page(client, headers, "onboarding")
        assert any(c.get("view", {}).get("type") == "setup" and c["view"].get("step") == "days"
                   for c in screen["cards"])
        assert "2–3 порции овощей в день" in str(screen)
        screen = await submit(client, headers, screen, label="Вт")
        screen = await submit(client, headers, screen, label="Ср")
        screen = await submit(client, headers, screen, label="Подтвердить дни")

    async with world.session_factory() as session:
        draft = await session.get(Assignment, aid)
        assert draft.level_id == level_id and draft.level_snapshot == snapshot
        assert draft.setup_step in {"params", "prep", "done"}
        assert draft.target_per_week == frequency
        assert draft.planned_weekdays == [*days, 1, 2]


async def test_new_miniapp_setup_chooses_next_active_level(world, tmp_path, monkeypatch):
    await create_user(world, onboarded=False, levels={})
    async with world.session_factory.begin() as session:
        profile = await session.scalar(select(UserProfile))
        profile.onboarding_step = "tasks"
        first = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        first.is_active = False
        next_level = (await asg.first_levels(session, direction="nutrition"))[0]

    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        screen = await open_page(client, headers, "onboarding")
    nutrition_setup = next(c["view"] for c in screen["cards"]
                           if c.get("view", {}).get("type") == "setup"
                           and c["view"].get("direction") == "Питание")
    assert nutrition_setup["title"] == next_level.title
