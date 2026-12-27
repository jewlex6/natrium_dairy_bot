"""Пометка «демо» вне демо-режима и поле тренера в профиле ученика."""

import httpx
import pytest
from sqlalchemy import select

from natrium.admin.app import create_app
from natrium.models import TelegramUser, Trainer, TrainerNotification
from natrium.services.trainers import TrainerError, assign_trainer, enqueue_notification
from tests.test_admin import CSRF_RE, app, client, login  # noqa: F401  (app, client — фикстуры)

EMPTY = "Впиши @username тренера. Чтобы убрать тренера, нажми «Снять тренера»"


@pytest.fixture
async def student(client, session_factory):  # noqa: F811
    """Ученик с открытым профилем: (номер, CSRF)."""
    await login(client)
    csrf = CSRF_RE.search((await client.get("/users")).text).group(1)
    async with session_factory() as s:
        uid = await s.scalar(select(TelegramUser.id).where(TelegramUser.telegram_id == 1001))
    await client.post(f"/users/{uid}/student", data={"csrf_token": csrf, "mode": "forever"})
    return uid, csrf


async def state(session_factory, uid):
    async with session_factory() as s:
        user = await s.get(TelegramUser, uid)
        trainers = list(await s.scalars(select(Trainer.username)))
        pending = len(list(await s.scalars(select(TrainerNotification.id))))
        return user.trainer_id, user.is_demo, trainers, pending


async def queue(session_factory, uid, clock):
    async with session_factory() as s:
        trainer_id = await s.scalar(select(TelegramUser.trainer_id).where(TelegramUser.id == uid))
        await enqueue_notification(s, trainer_id=trainer_id, user_id=uid, kind="test", ref_key="t:1",
                                   body="уведомление", not_before=clock.now())
        await s.commit()


@pytest.mark.parametrize("marked,value", [(False, "1"), (False, "0"), (False, ""), (True, "0"), (True, "1")])
async def test_demo_flag_is_not_found_without_demo_mode(client, session_factory, student, marked, value):  # noqa: F811
    uid, csrf = student
    async with session_factory() as s:
        (await s.get(TelegramUser, uid)).is_demo = marked
        await s.commit()
    page = await client.get(f"/users/{uid}", params={"section": "more"})
    assert page.status_code == 200 and 'id="trainer"' in page.text and "demo-flag" not in page.text
    r = await client.post(f"/users/{uid}/demo-flag", data={"csrf_token": csrf, "value": value})
    assert r.status_code == 404
    assert (await state(session_factory, uid))[1] is marked


async def test_demo_flag_button_in_demo_mode(app, client, session_factory, student):  # noqa: F811
    uid, csrf = student
    app.state.settings = app.state.settings.model_copy(update={"demo_mode": True})
    assert "demo-flag" in (await client.get(f"/users/{uid}", params={"section": "more"})).text
    r = await client.post(f"/users/{uid}/demo-flag", data={"csrf_token": csrf, "value": "1"})
    assert r.status_code == 303 and (await state(session_factory, uid))[1] is True


@pytest.mark.parametrize("username", ["", "   "])
async def test_empty_trainer_field_keeps_trainer(client, session_factory, clock, student, username):  # noqa: F811
    uid, csrf = student
    data = {"csrf_token": csrf, "username": username}
    r = await client.post(f"/users/{uid}/trainer", data=data)  # тренера ещё нет
    assert EMPTY in (await client.get(r.headers["location"])).text
    assert await state(session_factory, uid) == (None, False, [], 0)

    await client.post(f"/users/{uid}/trainer", data={"csrf_token": csrf, "username": "@coach_one"})
    await queue(session_factory, uid, clock)
    before = await state(session_factory, uid)
    r = await client.post(f"/users/{uid}/trainer", data=data)
    assert r.status_code == 303 and "trainer=" not in r.headers["location"]
    assert EMPTY in (await client.get(r.headers["location"])).text
    assert await state(session_factory, uid) == before and before[0] is not None and before[3] == 1
    async with session_factory() as s:
        with pytest.raises(TrainerError, match="Снять тренера"):
            await assign_trainer(s, uid, username, actor_id=1, now=clock.now())


async def test_remove_trainer_asks_and_names_pending(client, session_factory, clock, student):  # noqa: F811
    uid, csrf = student
    await client.post(f"/users/{uid}/trainer", data={"csrf_token": csrf, "username": "@coach_one"})

    async def remove_form() -> str:
        page = (await client.get(f"/users/{uid}", params={"section": "more"})).text
        assert 'name="remove" value="1" form="trainer-remove"' in page
        return page.split('id="trainer-remove"')[1].split(">")[0]

    form = await remove_form()
    assert "data-confirm=\"Снять тренера @coach_one" in form and "удалятся" not in form
    await queue(session_factory, uid, clock)
    assert "Неотправленные уведомления тренеру об этом ученике удалятся: 1." in await remove_form()

    r = await client.post(f"/users/{uid}/trainer", data={"csrf_token": csrf, "remove": "1"})
    assert r.status_code == 303 and "trainer=removed" in r.headers["location"]
    assert await state(session_factory, uid) == (None, False, ["coach_one"], 0)
