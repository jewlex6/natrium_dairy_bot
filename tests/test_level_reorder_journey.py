"""PostgreSQL journey invariants when an editor reorders active level slots."""
from datetime import date, time

import pytest
from sqlalchemy import select

from natrium.models import Assignment, DirectionWeek, Level
from natrium.services import assignments as asg
from natrium.services.catalog import seed_catalog
from natrium.services.catalog_admin import reorder_levels, set_level_active
from natrium.services.level_variants import VARIANT_OPTIONS
from natrium.services.schedule import MORNING
from tests.factories import assignments_of, authorization, create_user, events_of, habit_client, msk, open_page, play_week, slot_of


async def _active(session, direction="nutrition"):
    return list((await session.scalars(select(Level).where(
        Level.direction_code == direction, Level.is_active.is_(True)
    ).order_by(Level.position))).all())


async def _move(session_factory, direction, source_key, target_key):
    async with session_factory.begin() as session:
        rows = await _active(session, direction)
        source = next(row for row in rows if row.key == source_key)
        target = next(row for row in rows if row.key == target_key)
        result = await reorder_levels(
            session, str(source.id), direction, str(target.id),
            ",".join(str(row.id) for row in rows),
            ",".join(row.updated_at.isoformat() for row in rows),
        )
        assert result.changed
        return source.id


async def test_reorder_changes_first_assignment_and_preserves_snapshot_and_level_metadata(world):
    moved_id = await _move(world.session_factory, "nutrition", "nutrition.vegetables", "nutrition.protein")
    async with world.session_factory.begin() as session:
        first, = await asg.first_levels(session, direction="nutrition")
        assert first.key == "nutrition.protein"
        uid = await create_user(world, levels={})
        assignment = await asg.create_setup_assignment(session, uid, first)
        assignment_id = assignment.id
        assignment_snapshot = dict(assignment.level_snapshot)
        assert assignment.level_snapshot["key"] == "nutrition.protein"
        advanced = next(row for row in await _active(session) if row.key == "nutrition.drinks")
        advanced.rules = {**advanced.rules, "configured_alternative": {
            "title": "Белок в обед", "task_text": "Добавить белок в обед.",
            "checklist_template": "Белок в обед", "why_text": "Простая замена.",
            "plan_b_text": "Маленькая порция", "cadence": "daily", "target_per_week": 1,
            "report_scope": "day",
        }}
        variant_user = await create_user(world, telegram_id=779, levels={})
        variant_assignment = await asg.create_setup_assignment(session, variant_user, advanced)
        variant_assignment_id = variant_assignment.id
        variant_snapshot = dict(variant_assignment.level_snapshot)
        assert variant_assignment.level_snapshot[VARIANT_OPTIONS]["alternative"]["title"] == "Белок в обед"

    # Moving across the boundary only changes the slot: the source's tier and rules remain its own.
    async with world.session_factory.begin() as session:
        rows = await _active(session)
        source = await session.get(Level, moved_id)
        target = next(row for row in rows if row.key == "nutrition.drinks")
        before = (source.tier, source.difficulty, source.rules, source.key, source.id)
        expected_ids = [row.id for row in rows]
        result = await reorder_levels(
            session, str(source.id), "nutrition", str(target.id),
            ",".join(map(str, expected_ids)), ",".join(row.updated_at.isoformat() for row in rows),
        )
        assert result.changed
        assert (source.tier, source.difficulty, source.rules, source.key, source.id) == before
        assert [row.position for row in result.levels] == list(range(1, len(rows) + 1))
        source_index, target_index = expected_ids.index(source.id), expected_ids.index(target.id)
        expected_after = expected_ids.copy()
        expected_after.insert(target_index, expected_after.pop(source_index))
        assert [row.id for row in result.levels] == expected_after
    async with world.session_factory() as session:
        existing = await session.get(Assignment, assignment_id)
        assert existing.level_snapshot == assignment_snapshot
        variant_existing = await session.get(Assignment, variant_assignment_id)
        assert variant_existing.level_snapshot == variant_snapshot
        moved = await session.get(Level, moved_id)
        advanced = await session.scalar(select(Level).where(Level.key == "nutrition.drinks"))
        assert (moved.position, moved.tier) == (8, "main")
        assert (advanced.position, advanced.tier) == (7, "advanced")
        assert advanced.rules["configured_alternative"]["title"] == "Белок в обед"


async def test_repeated_seed_preserves_editor_order_custom_and_retired_rows(world):
    async with world.session_factory.begin() as session:
        rows = await _active(session)
        custom = Level(
            key="nutrition.custom_journey", direction_code="nutrition", position=30, tier="advanced",
            difficulty=1, title="Ручной уровень", task_text="Ручная практика",
            checklist_template="Ручная практика", cadence="daily", target_per_week=1,
            day_mode="any", report_scope="day", plan_b_text="Коротко", why_text="Смысл",
            required_params=[], rules={"owner_field": "keep-me"}, is_active=True,
            seed_snapshot=None,
        )
        retired = Level(
            key="nutrition.shopping", direction_code="nutrition", position=10, tier="advanced",
            difficulty=2, title="Исторический номер", task_text="Сохранённая практика",
            checklist_template="Сохранённая практика", cadence="daily", target_per_week=1,
            day_mode="any", report_scope="day", plan_b_text="Коротко", why_text="Смысл",
            required_params=[], rules={}, is_active=False, seed_snapshot={"position": 10},
        )
        custom_after_retired = Level(
            key="nutrition.custom_after_retired", direction_code="nutrition", position=11, tier="advanced",
            difficulty=1, title="Ручной второй", task_text="Ручная практика", checklist_template="Практика",
            cadence="daily", target_per_week=1, day_mode="any", report_scope="day", plan_b_text="Коротко",
            why_text="Смысл", required_params=[], rules={"preserve": True}, is_active=True, seed_snapshot=None,
        )
        session.add_all([custom, retired, custom_after_retired])
        await session.flush()
        # Put the custom slot first, and move a seeded level across main/advanced.
        active_rows = await _active(session)
        ids = [row.id for row in active_rows]
        versions = [row.updated_at.isoformat() for row in active_rows]
        await reorder_levels(session, str(custom.id), "nutrition", str(rows[0].id),
                             ",".join(map(str, ids)), ",".join(versions))
        moved = next(row for row in rows if row.key == "nutrition.food_diary")
        ids = [row.id for row in await _active(session)]
        versions = [row.updated_at.isoformat() for row in await _active(session)]
        await reorder_levels(session, str(moved.id), "nutrition", str(rows[-1].id),
                             ",".join(map(str, ids)), ",".join(versions))
        custom_id, retired_id = custom.id, retired.id
        custom.rules = {"owner_field": "keep-me", "editor_choice": 7}
        custom.title = "Ручной заголовок"
        custom_position = custom.position
        custom_after_id = custom_after_retired.id
        positions_before_seed = {row.key: row.position for row in await session.scalars(
            select(Level).order_by(Level.key)
        )}

    for _ in range(2):
        async with world.session_factory.begin() as session:
            await seed_catalog(session)
            assert {row.key: row.position for row in await session.scalars(select(Level).order_by(Level.key))} == \
                positions_before_seed

    async with world.session_factory() as session:
        custom = await session.get(Level, custom_id)
        retired = await session.get(Level, retired_id)
        assert (custom.position, custom.is_active, custom.key, custom.title) == (
            custom_position, True, "nutrition.custom_journey", "Ручной заголовок",
        )
        assert custom.rules == {"owner_field": "keep-me", "editor_choice": 7}
        assert retired.position == 10 and retired.position > 9 and not retired.is_active and retired.id == retired_id
        assert (await session.get(Level, custom_after_id)).position == 30
        rows = await _active(session)
        assert rows[0].id == custom_id
        assert next(row for row in rows if row.key == "nutrition.food_diary").tier == "main"


@pytest.mark.parametrize("archived", [False, True])
async def test_reorder_progression_does_not_complete_main_early(world, archived):
    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9))
    user_id = await create_user(
        world, levels={"nutrition.fats": {"frequency": 6, "already_doing": True}}, start_date=start,
    )
    async with world.session_factory() as session:
        assigned = await session.scalar(select(Assignment).where(
            Assignment.user_id == user_id, Assignment.status == "active",
            Assignment.level_snapshot["key"].astext == "nutrition.fats",
        ))
        assigned_level_id = assigned.level_id
        assert (await session.get(Level, assigned_level_id)).position == 3
    # Reordering after issuance moves the current main level from slot 3 to slot 4,
    # then inserts the advanced level immediately after it.
    await _move(world.session_factory, "nutrition", "nutrition.plate", "nutrition.vegetables")
    await _move(world.session_factory, "nutrition", "nutrition.drinks", "nutrition.water")
    if archived:
        async with world.session_factory.begin() as session:
            row = await session.scalar(select(Level).where(Level.key == "nutrition.protein"))
            row.is_active = False
    async with world.session_factory() as session:
        assigned_level = await session.get(Level, assigned_level_id)
        advanced = await session.scalar(select(Level).where(Level.key == "nutrition.drinks"))
        assert (assigned_level.position, assigned_level.tier) == (4, "main")
        assert (advanced.position, advanced.tier) == (5, "advanced")
    await play_week(world, user_id, start, {"nutrition": 6})
    # The active assignment was created from the moved key; archived numbering remains historical.
    assert not await events_of(world, "direction_main_completed")
    async with world.session_factory() as session:
        assignment = await session.scalar(select(Assignment).where(
            Assignment.user_id == user_id, Assignment.status == "active", Assignment.level_id == assigned_level_id,
        ))
        assert assignment.level_snapshot["key"] == "nutrition.fats"
        weeks = await session.scalars(select(DirectionWeek).where(DirectionWeek.user_id == user_id))
        assert all(row.level_key == "nutrition.fats" for row in weeks)
        pending = await session.scalar(select(Assignment).where(
            Assignment.user_id == user_id, Assignment.status == "setup"
        ))
        assert pending.level_snapshot["key"] == "nutrition.drinks"


@pytest.mark.parametrize(
    "target_key,target_position,next_key",
    [
        ("nutrition.plate", 4, "nutrition.water"),
        ("nutrition.daily_portions", 9, None),
    ],
)
async def test_checkpoint_after_reorder_and_removal_keeps_issued_history(
    world, target_key, target_position, next_key,
):
    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9))
    uid = await create_user(
        world, levels={"nutrition.fats": {"frequency": 6, "already_doing": True}}, start_date=start,
    )
    await world.tick(slot_of(start, MORNING, time(8, 30)))
    async with world.session_factory() as session:
        issued = await session.scalar(select(Assignment).where(
            Assignment.user_id == uid, Assignment.status == "active",
            Assignment.level_snapshot["key"].astext == "nutrition.fats",
        ))
        week = await session.scalar(select(DirectionWeek).where(
            DirectionWeek.user_id == uid, DirectionWeek.direction_code == "nutrition",
        ))
        assert issued is not None and week is not None
        assert (week.level_key, week.level_position) == ("nutrition.fats", 3)
        issued_id, level_id = issued.id, issued.level_id
        issued_snapshot = dict(issued.level_snapshot)

    await _move(world.session_factory, "nutrition", "nutrition.fats", target_key)
    async with world.session_factory() as session:
        level = await session.get(Level, level_id)
        assert level.position == target_position
        positions_before_removal = {item.key: item.position for item in (await session.scalars(select(Level).where(
            Level.direction_code == "nutrition", Level.is_active.is_(True),
        ))).all()}

    async with world.session_factory.begin() as session:
        level = await session.get(Level, level_id)
        removed = await set_level_active(
            session, level.id, "nutrition", level.updated_at, active=False, confirmed=True,
        )
        assert removed.changed and not removed.obj.is_active
    async with world.session_factory() as session:
        positions_after_removal = {item.key: item.position for item in (await session.scalars(select(Level).where(
            Level.direction_code == "nutrition", Level.is_active.is_(True),
        ))).all()}
        assert positions_after_removal == {
            key: position for key, position in positions_before_removal.items() if key != "nutrition.fats"
        }

    await play_week(world, uid, start, {"nutrition": 6})
    pending = await assignments_of(world, uid, "setup")
    if next_key is not None:
        assert len(pending) == 1 and pending[0].level_snapshot["key"] == next_key
        async with world.session_factory() as session:
            next_level = await session.get(Level, pending[0].level_id)
            assert next_level.position == target_position + 1
        assert await events_of(world, "direction_completed") == []
    else:
        assert pending == []
        completed = await events_of(world, "direction_completed")
        assert len(completed) == 1 and completed[0].payload["direction"] == "nutrition"

    async with world.session_factory() as session:
        week = await session.scalar(select(DirectionWeek).where(
            DirectionWeek.user_id == uid, DirectionWeek.direction_code == "nutrition",
        ))
        issued = await session.get(Assignment, issued_id)
        level = await session.get(Level, level_id)
        assert week is not None and (week.level_key, week.level_position) == ("nutrition.fats", 3)
        assert issued.level_snapshot == issued_snapshot and issued.level_id == level_id
        assert not level.is_active
        if next_key is None:
            assert issued.pending_close_reason == "consolidated" and issued.closes_at_week is not None


async def test_diary_tasks_hint_follows_key_after_slot_seven_reorder(world, tmp_path, monkeypatch):
    await _move(world.session_factory, "nutrition", "nutrition.food_diary", "nutrition.drinks")
    diary_user = await create_user(world, levels={"nutrition.food_diary": {}})
    slot_seven_user = await create_user(world, telegram_id=778, levels={"nutrition.drinks": {}})
    async with habit_client(world, tmp_path, monkeypatch) as client:
        diary = await open_page(client, authorization(777, world.clock.now()), "tasks")
        other = await open_page(client, authorization(778, world.clock.now()), "tasks")
    assert "Пищевой дневник" in str(diary)
    assert "Пищевой дневник" not in str(other)
    async with world.session_factory() as session:
        assignment = await session.scalar(select(Assignment).where(Assignment.user_id == diary_user))
        assert assignment.level_snapshot["key"] == "nutrition.food_diary"
        assert assignment.level_snapshot["rules"]["diary_prompt"]
        other_assignment = await session.scalar(select(Assignment).where(Assignment.user_id == slot_seven_user))
        assert other_assignment.level_snapshot["key"] == "nutrition.drinks"


async def test_checkpoint_from_last_main_level_emits_main_completion(world):
    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9))
    await _move(world.session_factory, "nutrition", "nutrition.food_diary", "nutrition.drinks")
    user_id = await create_user(
        world, levels={"nutrition.food_diary": {"frequency": 6, "already_doing": True}}, start_date=start,
    )
    await play_week(world, user_id, start, {"nutrition": 6})
    events = await events_of(world, "direction_main_completed")
    assert len(events) == 1 and events[0].payload["direction"] == "nutrition"
    async with world.session_factory() as session:
        pending = await session.scalar(select(Assignment).where(
            Assignment.user_id == user_id, Assignment.status == "setup"
        ))
        assert pending.level_snapshot["key"] == "nutrition.daily_portions"
