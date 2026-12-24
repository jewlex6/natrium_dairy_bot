"""Personal selection and completion of weekly mini-challenges."""
from datetime import date

import pytest
from sqlalchemy import select

from natrium.models import PointsLedger
from natrium.services.challenges import (
    challenge_for_week,
    choose_position,
    complete_challenge,
)
from tests.factories import create_user, msk, play_week


def test_food_phases_and_queue():
    for level, first in (("nutrition.vegetables", 1), ("nutrition.protein", 3), ("nutrition.fats", 5)):
        assert choose_position(level, True, False, []) == first
        assert choose_position(level, True, True, []) == first + 1
        assert choose_position(level, False, False, [first]) == first + 1
    for level, position in (("nutrition.plate", 7), ("nutrition.water", 9), ("nutrition.meal_prep", 11), ("nutrition.food_diary", 13)):
        assert choose_position(level, True, False, []) == position
        assert choose_position(level, False, False, [position]) == 8
    history = []
    for _ in range(25):
        history.append(choose_position(None, False, False, history))
    assert history == [8, 10, 12, 14, 15, 16, 17, 18, *range(19, 27), *range(19, 27), 19]


async def test_selection_is_stable_and_completion_is_once(world):
    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, levels={"nutrition.vegetables": {}}, start_date=start, access_days=100)
    await play_week(world, uid, start, {"nutrition": 0})
    async with world.session_factory.begin() as session:
        first = await challenge_for_week(session, uid, 1)
        assert first.position == 1
        assert await challenge_for_week(session, uid, 1) == first
        assert (await complete_challenge(session, uid, 1, world.clock.now())).status == "ok"
        assert (await complete_challenge(session, uid, 1, world.clock.now())).status == "already"
        ledger = (await session.scalars(select(PointsLedger).where(
            PointsLedger.user_id == uid, PointsLedger.reason == "challenge"))).all()
        assert [row.points for row in ledger] == [50]
        assert (await challenge_for_week(session, uid, 1)).completed


async def test_previous_week_and_second_phase(world):
    from datetime import timedelta

    from natrium.bot.checklist_view import checklist_keyboard
    from natrium.services.checklists import load_snapshot

    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, levels={"nutrition.vegetables": {}}, start_date=start, access_days=100)
    await play_week(world, uid, start, {})
    checklists = await play_week(world, uid, start + timedelta(days=7), {}, days=1, close=False)
    async with world.session_factory.begin() as session:
        snap = await load_snapshot(session, checklists[0].id, now=world.clock.now())
        assert snap.challenge.position == 2
        assert any(btn.callback_data == "mc:2" for row in checklist_keyboard(snap).inline_keyboard for btn in row)
        assert (await complete_challenge(session, uid, 1, world.clock.now())).status == "ok"
        assert (await complete_challenge(session, uid, 3, world.clock.now())).status == "unavailable"
        assert (await challenge_for_week(session, uid, 2)).completed is False


@pytest.mark.parametrize("protected", [None, "completed", "legacy"])
async def test_live_nutrition_change_updates_only_unfinished_new_selection(world, protected):
    from datetime import timedelta

    from natrium.models import Assignment, ChallengeSelection
    from natrium.services import progression
    from natrium.services.checklists import load_snapshot
    from natrium.services.week_summary import build_week_summary_data
    from tests.factories import complete_card

    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, levels={"nutrition.vegetables": {}}, start_date=start, access_days=100)
    await play_week(world, uid, start, {"nutrition": 6})
    await play_week(world, uid, start + timedelta(days=7), {"nutrition": 6})
    [checklist] = await play_week(world, uid, start + timedelta(days=14), {}, days=1, close=False)
    async with world.session_factory.begin() as session:
        card = await session.scalar(select(Assignment).where(
            Assignment.user_id == uid, Assignment.status == "setup", Assignment.direction_code == "nutrition"))
        card_id = card.id
        before = await challenge_for_week(session, uid, 3)
        assert before.position == 2
        if protected == "completed":
            assert (await complete_challenge(session, uid, 3, world.clock.now())).status == "ok"
        elif protected == "legacy":
            selection = await session.get(ChallengeSelection, (uid, 3))
            selection.legacy = True

    result = await complete_card(world, card_id, already_doing=True)
    assert result.applied_now and result.redraw_checklist_ids == [checklist.id]
    expected = 2 if protected else 4
    async with world.session_factory.begin() as session:
        # Repeated live transitions and changes to frequency must not redo the selection.
        await progression.lock_profile(session, uid)
        await progression.apply_now(session, uid, world.clock.now(), directions=["nutrition"])
        snap = await load_snapshot(session, checklist.id, now=world.clock.now())
        assert snap.challenge.position == expected
        assert snap.challenge.completed == (protected == "completed")
        assert snap.lines[0].assignment_id == card_id
        first = await complete_challenge(session, uid, 3, world.clock.now())
        assert first.status == ("already" if protected == "completed" else "ok")
        assert (await complete_challenge(session, uid, 3, world.clock.now())).status == "already"
        amounts = list(await session.scalars(select(PointsLedger.points).where(
            PointsLedger.user_id == uid, PointsLedger.reason == "challenge")))
        assert amounts == [50]
        summary = await build_week_summary_data(session, uid, 3)
        assert summary["challenge"] == {"week": 3, "position": expected, "text": snap.challenge.text, "completed": True}


async def test_maintenance_challenge_sent_only_once_a_week(world):
    from datetime import timedelta

    start = date(2026, 11, 30)
    world.clock.set(msk(2026, 11, 30, 9, 0))
    uid = await create_user(world, levels={}, start_date=start, access_days=100)
    first = await play_week(world, uid, start, {}, days=2, close=False)
    assert first[0].message_id is not None
    assert first[1].message_id is None
    async with world.session_factory.begin() as session:
        assert (await complete_challenge(session, uid, 1, world.clock.now())).status == "ok"
    rest = await play_week(world, uid, start + timedelta(days=2), {}, days=5)
    assert all(c.message_id is None for c in rest)
    [next_week] = await play_week(world, uid, start + timedelta(days=7), {}, days=1, close=False)
    assert next_week.message_id is not None
