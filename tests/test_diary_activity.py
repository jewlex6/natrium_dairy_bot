from datetime import date
from decimal import ROUND_DOWN, localcontext
from uuid import uuid4

import pytest

from natrium.models import ActivityEntry
from natrium.services.nutrition import activity
from natrium.services.nutrition.calculator import calculate_targets
from natrium.services.nutrition.meals import Nutrients
from natrium.services.nutrition.profile import Profile
from tests.factories import PROFILE, create_user

TODAY = "2026-12-07"
DAILY_PROFILE = {**PROFILE, "height_cm": 180, "weight_kg": 80, "workout_minutes": 45}
DAILY_BASE = {"kcal": 2490, "protein": 160, "fat": 69, "carbs": 307}
WITH_TRAINING = {"kcal": 2730, "protein": 160, "fat": 78, "carbs": 346.8}


def test_v1_base_bonus_credit_rounding_and_cap():
    with localcontext(rounding=ROUND_DOWN, prec=7):
        profile = Profile.model_validate(DAILY_PROFILE)
        assert calculate_targets(profile)[0]["kcal"] == 2650
        assert calculate_targets(profile, "daily")[0] == DAILY_BASE
        strength = activity.Entry(
            id=uuid4(), version=1, date=date.fromisoformat(TODAY), kind="strength", minutes=60, intensity="moderate",
        )
        for goal, expected in [("cut", 160), ("maintain", 240), ("gain", 290)]:
            assert activity.bonus_v1([strength], weight_kg=80, goal=goal) == expected
        walk = strength.model_copy(update={"kind": "walk", "minutes": 4, "intensity": "light"})
        assert activity.bonus_v1([walk, walk], weight_kg=40, goal="maintain") == 20
        run = strength.model_copy(update={"kind": "run", "minutes": 90, "intensity": "hard"})
        assert activity.bonus_v1([run], weight_kg=80, goal="maintain") == 900
        assert activity.bonus_v1([run, run], weight_kg=80, goal="maintain") == 1500
        assert activity.add_bonus_v1(Nutrients.model_validate(DAILY_BASE), 240).model_dump() == WITH_TRAINING



async def test_legacy_training_versions_and_tombstones_are_owner_scoped(world):
    first = await create_user(world, levels={})
    second = await create_user(world, telegram_id=778, levels={})
    entry_id = uuid4()
    today = date.fromisoformat(TODAY)
    initial = activity.Write(version=0, date=TODAY, kind="strength", minutes=60, intensity="moderate")
    moved = initial.model_copy(update={"version": 1, "date": "2026-12-06"})
    async with world.session_factory.begin() as session:
        assert (await activity.put(session, first, entry_id, initial, today)).version == 1
        assert (await activity.put(session, second, entry_id, initial, today)).version == 1
    async with world.session_factory.begin() as session:
        assert (await activity.put(session, first, entry_id, initial, today)).version == 1
        assert (await activity.put(session, first, entry_id, moved, today)).date == date(2026, 12, 6)
        with pytest.raises(activity.Conflict):
            await activity.put(session, first, entry_id, initial, today)
        await activity.delete(session, first, entry_id, 2)
    async with world.session_factory.begin() as session:
        await activity.delete(session, first, entry_id, 2)
        with pytest.raises(activity.Conflict):
            await activity.put(session, first, entry_id, initial, today)
        untouched = await session.get(ActivityEntry, (second, activity.MANUAL_SOURCE, entry_id))
        assert untouched.version == 1 and untouched.local_date == today
