"""Очки демо-ученика, заданные вручную в карточке админки."""

import pytest
from sqlalchemy import select

from natrium.models import PointsLedger, TelegramUser
from natrium.services import rewards
from natrium.services.demo import DemoError, DemoNotAllowed, parse_points, set_points
from tests.demo_helpers import dworld  # noqa: F401
from tests.test_admin_demo import make_client
from tests.test_demo_web import setup_student

FIELD = 'class="pp-points-form"'


async def state(w, uid):
    async with w.session_factory() as s:
        r = await rewards.get_rewards(s, uid, lock=False)
        total = sum((await s.scalars(select(PointsLedger.points).where(PointsLedger.user_id == uid))).all())
        assert total == r.points  # журнал всегда сходится с балансом
        return r.points, r.spent_points, r.status_key


async def test_points_are_edited_grow_and_keep_status_after_purchase(dworld):
    w = dworld
    uid = await setup_student(w)
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=True)
    url = f"/users/{uid}/demo/points"

    async def put(value):
        return await client.post(url, data={"csrf_token": csrf, "points": value})

    async with client:
        card = (await client.get(f"/users/{uid}/profile?section=points")).text
        assert FIELD in card and 'name="points" value="0"' in card
        r = await put("500")
        assert r.status_code == 303 and r.headers["location"] == f"/users/{uid}?section=points#section"
        assert await state(w, uid) == (500, 0, "rhythm")
        card = (await client.get(f"/users/{uid}/profile?section=points")).text
        assert 'name="points" value="500"' in card and "изменено в демо-режиме" in card

        async with w.session_factory.begin() as s:
            assert await rewards.purchase_freeze(s, uid, key="t:buy", now=w.clock.now(), expected_points=500,
                                                 expected_freezes=1)
        assert await state(w, uid) == (300, 200, "rhythm")
        async with w.session_factory.begin() as s:
            await rewards.award(s, uid, reason="daily_done", key="t:earn", now=w.clock.now())
        assert (await client.get(url)).json() == {"points": 310, "earned": 510, "status": "В ритме"}

        await put("310")  # то же число ничего не пишет
        async with w.session_factory() as s:
            assert len((await s.scalars(select(PointsLedger).where(PointsLedger.user_id == uid))).all()) == 3
        await put("0")
        assert await state(w, uid) == (0, 200, "start")
        async with w.session_factory.begin() as s:
            await rewards.rebuild_rewards(s, uid, w.clock.now())
        assert await state(w, uid) == (0, 200, "start")


@pytest.mark.parametrize("raw", ["", "-1", "1.5", "abc", "1000001", "9" * 5000, "²"])
async def test_bad_value_changes_nothing(dworld, raw):
    w = dworld
    uid = await setup_student(w)
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=True)
    async with client:
        r = await client.post(f"/users/{uid}/demo/points", data={"csrf_token": csrf, "points": raw})
        assert r.status_code == 303 and "demo_done=" in r.headers["location"]
    assert await state(w, uid) == (0, 0, "start")
    with pytest.raises(DemoError):
        parse_points(raw)


async def test_points_need_demo_mode_flag_and_csrf(dworld):
    w = dworld
    uid = await setup_student(w)
    url = f"/users/{uid}/demo/points"
    client, csrf = await make_client(w.session_factory, w.settings, w.clock, demo_mode=False)
    async with client:
        assert (await client.post(url, data={"csrf_token": csrf, "points": "5"})).status_code == 404
        assert (await client.get(url)).status_code == 404
        assert FIELD not in (await client.get(f"/users/{uid}/profile?section=points")).text
    client, _ = await make_client(w.session_factory, w.settings, w.clock, demo_mode=True)
    async with client:
        assert (await client.post(url, data={"points": "5"})).status_code == 403
    async with w.session_factory() as s:
        user = await s.get(TelegramUser, uid)
        user.is_demo = False
        with pytest.raises(DemoNotAllowed):
            await set_points(s, user, 5, w.clock.now(), w.settings.model_copy(update={"demo_mode": True}))
    assert await state(w, uid) == (0, 0, "start")
