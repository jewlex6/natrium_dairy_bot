"""Покупка заморозок через подписанные команды Mini App."""

import asyncio

import pytest
from sqlalchemy import select

from natrium.models import PointsLedger
from natrium.services import rewards
from natrium.services.habit_actions import FreezePurchaseView
from tests.factories import (
    HABITS,
    authorization,
    create_user,
    habit_client,
    open_page,
    screen,
)


def freeze_offer(page):
    """Предложение покупки внутри блока «Заморозки» в статистике."""
    return next(card["view"] for card in page["cards"] if card.get("view", {}).get("type") == "points")["freeze"]


async def seed_balance(world, uid, balance, freezes):
    async with world.session_factory.begin() as session:
        r = await rewards.get_rewards(session, uid)
        r.freezes = freezes
        if balance:
            await rewards.award(session, uid, reason="challenge", key=f"test:earned:{uid}",
                                points=balance, now=world.clock.now(), notify=False, rewards=r)


@pytest.mark.parametrize(("balance", "freezes", "can_buy"), [
    (199, 1, False), (200, 1, True), (201, 2, False), (400, 0, True),
])
async def test_purchase_boundaries(world, tmp_path, monkeypatch, balance, freezes, can_buy):
    uid = await create_user(world)
    await seed_balance(world, uid, balance, freezes)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        home = await open_page(client, headers, "home")
        assert home["hero"]["points"] == balance
        assert "freeze_purchase" not in [card.get("view", {}).get("type") for card in home["cards"]]
        view = freeze_offer(await open_page(client, headers, "stats"))
        assert view["freezes"] == freezes and view["price"] == 200 and view["capacity"] == 2
        assert view["missing_points"] == max(200 - balance, 0)
        assert view["available_points"] == balance
        assert ("buy" in view) == can_buy
        if can_buy:
            data = {"action": view["buy"]["action"]}
            assert (await client.post(HABITS, headers=headers, json={**data, "value": "1"})).status_code == 422
            updated = screen(await client.post(HABITS, headers=headers, json=data))
            assert updated["notice"] == "Заморозка куплена"
            assert freeze_offer(updated)["available_points"] == balance - 200
            assert freeze_offer(updated)["freezes"] == freezes + 1
            assert (await open_page(client, headers, "home"))["hero"]["points"] == balance - 200
            assert (await client.post(HABITS, headers=headers, json=data)).status_code == 409

    async with world.session_factory.begin() as session:
        r = await rewards.get_rewards(session, uid)
        assert r.points == balance - 200 * can_buy
        assert r.spent_points == 200 * can_buy
        assert r.freezes == freezes + can_buy
        purchases = (await session.scalars(select(PointsLedger).where(
            PointsLedger.user_id == uid, PointsLedger.reason == "freeze_purchase",
        ))).all()
        assert len(purchases) == int(can_buy)
        if purchases:
            assert purchases[0].points == -200
            assert purchases[0].checklist_id is None and purchases[0].program_week is None


async def test_parallel_purchase_and_rebuild_preserve_earned_points(world, tmp_path, monkeypatch):
    uid = await create_user(world)
    await seed_balance(world, uid, 500, 0)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        home = await open_page(client, headers, "home")
        stats = await open_page(client, headers, "stats")
        data = {"action": freeze_offer(stats)["buy"]["action"]}
        responses = await asyncio.gather(*(
            client.post(HABITS, headers=headers, json=data) for _ in range(2)
        ))
        assert sorted(response.status_code for response in responses) == [200, 409]
        updated = next(response.json() for response in responses if response.status_code == 200)
        assert freeze_offer(updated)["available_points"] == 300
        second = freeze_offer(updated)["buy"]
        updated = screen(await client.post(HABITS, headers=headers, json={"action": second["action"]}))
        assert freeze_offer(updated)["available_points"] == 100
        after = await open_page(client, headers, "home")
        assert after["hero"]["points"] == 100 and after["hero"]["status"] == home["hero"]["status"] == "В ритме"

    async with world.session_factory.begin() as session:
        r = await rewards.get_rewards(session, uid)
        assert (r.points, r.spent_points, r.freezes, r.status_key) == (100, 400, 2, "rhythm")
        # Заморозка расходуется при пропуске. Повторная пересборка не возвращает запас.
        r.freezes -= 1
        await session.flush()
        for _ in range(2):
            await rewards.rebuild_rewards(session, uid, world.clock.now())
            r = await rewards.get_rewards(session, uid)
            assert (r.points, r.spent_points, r.freezes, r.status_key) == (100, 400, 1, "rhythm")
        assert not await rewards.award(session, uid, reason="challenge", key=f"test:earned:{uid}",
                                       points=500, now=world.clock.now(), notify=False)
        await rewards.award(session, uid, reason="daily_done", key="test:new", now=world.clock.now(), notify=False)
        await session.flush()
        overview = await rewards.rewards_overview(session, uid)
        assert (overview.points, overview.available_points, overview.next_status_points) == (510, 110, 1500)


def test_freeze_view_contract():
    base = {"freezes": 1, "capacity": 2, "price": 200, "available_points": 199, "missing_points": 1}
    assert FreezePurchaseView(**base).buy is None
    with pytest.raises(ValueError):
        FreezePurchaseView(**base, buy={"label": "Купить", "action": "token"})
    with pytest.raises(ValueError):
        FreezePurchaseView(**base, unexpected=True)


async def test_purchased_freeze_is_used_and_not_restored_by_rebuild(world):
    from tests.test_progression import setup
    from tests.test_rewards import VEG, press_day, streak_days

    uid = await setup(world, VEG)
    await seed_balance(world, uid, 200, 0)
    await press_day(world, uid, 0, "n")
    async with world.session_factory.begin() as session:
        r = await rewards.get_rewards(session, uid)
        assert await rewards.purchase_freeze(
            session, uid, key="test:freeze", now=world.clock.now(),
            expected_points=r.points, expected_freezes=0,
        )
    await press_day(world, uid, 1, None)
    await press_day(world, uid, 2, None)
    assert await streak_days(world, uid) == ["filled", "frozen"]
    async with world.session_factory.begin() as session:
        r = await rewards.get_rewards(session, uid)
        state = (r.points, r.spent_points, r.freezes, r.streak)
        assert state[1:] == (200, 0, 1)
    async with world.session_factory.begin() as session:
        await rewards.rebuild_rewards(session, uid, world.clock.now())
        r = await rewards.get_rewards(session, uid)
        assert (r.points, r.spent_points, r.freezes, r.streak) == state


async def test_purchase_works_again_after_same_balance_and_stock_return(world, tmp_path, monkeypatch):
    """Баланс и запас вернулись к прежним: вторая покупка не упирается в ключ первой."""
    uid = await create_user(world)
    await seed_balance(world, uid, 400, 1)
    async with habit_client(world, tmp_path, monkeypatch) as client:
        headers = authorization(777, world.clock.now())
        for attempt in range(2):
            offer = freeze_offer(await open_page(client, headers, "stats"))
            assert (offer["available_points"], offer["freezes"]) == (400, 1)
            screen(await client.post(HABITS, headers=headers, json={"action": offer["buy"]["action"]}))
            async with world.session_factory.begin() as session:
                r = await rewards.get_rewards(session, uid)
                assert (r.points, r.spent_points, r.freezes) == (200, 200 * (attempt + 1), 2)
                r.freezes = 1
                await rewards.award(session, uid, reason="challenge", key=f"test:again:{attempt}", points=200,
                                    now=world.clock.now(), notify=False, rewards=r)
