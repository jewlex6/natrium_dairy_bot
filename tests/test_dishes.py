from uuid import uuid4

import pytest
from sqlalchemy import select

from natrium.models import SavedDish, TelegramUser, UserProfile
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.demo.reset import reset_student
from natrium.services.nutrition import dishes
from natrium.services.nutrition.meals import Item, make_food
from natrium.services.users import lock_telegram_user
from tests.factories import item


@pytest.mark.parametrize("demo", [False, True])
async def test_cleanup_deletes_only_owners_saved_dishes(session_factory, clock, demo):
    dish_id = uuid4()
    food = make_food("Завтрак", [Item.model_validate(item(source="label", estimated=True))])
    async with session_factory.begin() as session:
        for telegram_id in (101, 102):
            user = TelegramUser(telegram_id=telegram_id)
            session.add(user)
            await session.flush()
            session.add(UserProfile(user_id=user.id, timezone="UTC"))
            await lock_telegram_user(session, user.id)
            await dishes.save(session, user.id, dish_id, 0, food)
        owner_id = await session.scalar(select(TelegramUser.id).where(TelegramUser.telegram_id == 101))
        other_id = user.id

    async with session_factory.begin() as session:
        if demo:
            removed = await reset_student(session, owner_id, clock.now(), default_timezone="UTC")
            assert removed["saved_dishes"] == 1
        else:
            token = await request_deletion(session, owner_id, clock)
            assert token is not None
            assert await resolve_deletion(
                session, owner_id, token, clock, confirm=True, default_timezone="UTC",
            )

    async with session_factory() as session:
        assert await session.get(SavedDish, (owner_id, dish_id)) is None
        other = await dishes.get(session, other_id, dish_id)
        assert other.items == food.items
