"""PostgreSQL journey checks for reversible level removal."""
from datetime import date, time

import pytest
from sqlalchemy import select

from natrium.models import Assignment, Direction, Level
from natrium.services import assignments as asg
from natrium.services.path import direction_paths
from natrium.services.schedule import MORNING
from tests.factories import (
    authorization, create_user, habit_client, msk, open_page, assignments_of, play_week, slot_of,
)


@pytest.mark.parametrize("direction", ["nutrition", "activity", "sleep"])
async def test_starting_level_is_first_active_in_each_direction_after_first_removed(world, direction):
    async with world.session_factory.begin() as session:
        first = (await asg.first_levels(session, direction=direction))[0]
        first.is_active = False
    async with world.session_factory() as session:
        levels = await asg.first_levels(session)
        assert len(levels) == 3
        chosen = next(level for level in levels if level.direction_code == direction)
        ordered = list((await session.scalars(select(Level).where(
            Level.direction_code == direction, Level.is_active.is_(True)
        ).order_by(Level.position))).all())
        assert chosen.id == ordered[0].id
        directions = list((await session.scalars(select(Direction.code).order_by(Direction.position))).all())
        assert [level.direction_code for level in levels] == directions
    uid = await create_user(world, levels={})
    async with world.session_factory() as session:
        path = next(path for path in await direction_paths(session, uid) if path.code == direction)
        assert path.current_position > 1  # исходный номер карточки сохраняет дыру
        assert path.current_index == 1  # шкала показывает порядковый номер без дыры


async def test_new_assignment_rejects_stale_inactive_orm_level_and_keeps_existing_snapshot(world):
    uid = await create_user(world, levels={})
    async with world.session_factory() as stale_session:
        stale = await stale_session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        async with world.session_factory.begin() as writer:
            current = await writer.get(Level, stale.id)
            current.is_active = False
        async with world.session_factory.begin() as session:
            old = await session.scalar(select(Level).where(Level.key == "nutrition.meal_prep"))
            existing = await asg.create_setup_assignment(session, uid, old)
            original = dict(existing.level_snapshot)
        async with world.session_factory.begin() as session:
            existing = await session.get(Assignment, existing.id)
            with pytest.raises(asg.AssignmentError):
                await asg.create_setup_assignment(session, uid, stale)
            assert existing.level_snapshot == original


async def test_existing_assignment_snapshot_remains_visible_after_level_archived(world):
    uid = await create_user(world, levels={})
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        assignment = await asg.create_setup_assignment(session, uid, level)
        snapshot = dict(assignment.level_snapshot)
        level.is_active = False
        aid = assignment.id
    async with world.session_factory() as session:
        assignment = await session.get(Assignment, aid)
        assert assignment.level_snapshot == snapshot
        assert assignment.level_snapshot["key"] == "nutrition.vegetables"


async def test_path_keeps_issued_archived_level_and_hides_it_from_new_user(world):
    existing_id = await create_user(world, levels={"nutrition.vegetables": {"frequency": 4}})
    new_id = await create_user(world, telegram_id=778, levels={})
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        level.is_active = False
    async with world.session_factory() as session:
        old_path = await direction_paths(session, existing_id)
        new_path = await direction_paths(session, new_id)
        old_path = next(path for path in old_path if path.code == "nutrition")
        new_path = next(path for path in new_path if path.code == "nutrition")
        old = next((item for item in old_path.levels if item.position == 1), None)
        assert old is not None and old.state == "current"
        assert all(item.title != "2–3 порции овощей в день" for item in new_path.levels)


async def test_checkpoint_after_removal_moves_to_next_greater_active_position(world):
    """Journey regression: archive an issued current level, then cross its checkpoint."""
    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9))
    uid = await create_user(world, levels={"activity.walk_30": {"frequency": 6, "already_doing": True}}, start_date=start)
    await world.tick(slot_of(start, MORNING, time(8, 30)))
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "activity.walk_30"))
        level.is_active = False
    await play_week(world, uid, start, {"activity": 6})
    pending, = await assignments_of(world, uid, "setup")
    assert pending.level_snapshot["key"] == "activity.walk_45"


async def test_archived_assignment_is_rendered_in_mini_app_path(world, tmp_path, monkeypatch):
    await create_user(world, levels={"nutrition.vegetables": {"frequency": 4}})
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        level.is_active = False
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        path = await open_page(client, headers, "path", "nutrition")
        assert "2–3 порции овощей в день" in str(path)


async def test_archived_level_hidden_from_new_users_in_mini_app_path(world, tmp_path, monkeypatch):
    await create_user(world, telegram_id=778, levels={})
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        level.is_active = False
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(778, world.clock.now())
        path = await open_page(client, headers, "path", "nutrition")
        assert "2–3 порции овощей в день" not in str(path)
