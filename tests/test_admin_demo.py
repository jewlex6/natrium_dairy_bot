"""Админка: демо-метка ученика и слот демо-панели (DEMO_MODE) — HTTP."""

import re

import httpx
import pytest
from sqlalchemy import update

from natrium.admin import demo
from natrium.admin.app import create_app
from natrium.models import TelegramUser
from natrium.services.access import open_period
from natrium.services.admins import create_admin
from natrium.services.users import TelegramIdentity, register_user

PASSWORD = "correct horse battery"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
PANEL = "Демо-панель"


@pytest.fixture
async def ids(session_factory, clock):
    async with session_factory() as s:
        await create_admin(s, "anton", PASSWORD)
        out = []
        for i, name in enumerate(["Аня", "Боря"], start=1):
            user, _ = await register_user(s, TelegramIdentity(telegram_id=2000 + i, first_name=name),
                                          now=clock.now(), default_timezone="Europe/Moscow")
            out.append(user.id)
        for uid in out:  # профиль с демо-панелью есть только у учеников
            await open_period(s, uid, starts_at=clock.now())
        await s.commit()
    return out


class _Client(httpx.AsyncClient):
    """Клиент, который уже вошёл; `async with` только закрывает его."""

    async def __aenter__(self):
        return self


async def make_client(session_factory, settings, clock, demo_mode: bool):
    app = create_app(settings=settings.model_copy(update={"demo_mode": demo_mode}), session_factory=session_factory,
                     clock=clock)
    client = _Client(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    page = await client.get("/login")
    r = await client.post("/login", data={"username": "anton", "password": PASSWORD,
                                          "csrf_token": CSRF_RE.search(page.text).group(1), "next": "/users"})
    assert r.status_code == 303
    return client, CSRF_RE.search((await client.get("/users")).text).group(1)


async def mark_demo(session_factory, user_id: int, value: bool = True):
    async with session_factory() as s:
        await s.execute(update(TelegramUser).where(TelegramUser.id == user_id).values(is_demo=value))
        await s.commit()


async def is_demo(session_factory, user_id: int) -> bool:
    async with session_factory() as s:
        return (await s.get(TelegramUser, user_id)).is_demo


async def test_demo_mode_off_hides_panel_and_route_even_for_demo_student(session_factory, settings, clock, ids):
    await mark_demo(session_factory, ids[0])
    client, _ = await make_client(session_factory, settings, clock, demo_mode=False)
    async with client:
        card = await client.get(f"/users/{ids[0]}?section=demo", follow_redirects=True)
        assert card.status_code == 200 and PANEL not in card.text and "Демо-панель" not in card.text
        assert 'class="badge demo"' in card.text  # метка — данные ученика, видна всегда
        assert (await client.get(f"/users/{ids[0]}/demo")).status_code == 404
        assert (await client.post(f"/users/{ids[0]}/demo/anything", data={})).status_code == 404


async def test_demo_mode_on_requires_student_flag(session_factory, settings, clock, ids):
    await mark_demo(session_factory, ids[0])
    client, csrf = await make_client(session_factory, settings, clock, demo_mode=True)
    async with client:
        plain = await client.get(f"/users/{ids[1]}?section=demo", follow_redirects=True)
        assert PANEL not in plain.text and "Демо-панель" not in plain.text
        assert (await client.get(f"/users/{ids[1]}/demo")).status_code == 404
        assert (await client.post(f"/users/{ids[1]}/demo/x", data={"csrf_token": csrf})).status_code == 404
        flagged = await client.get(f"/users/{ids[0]}?section=demo", follow_redirects=True)
        assert "Демо-панель" in flagged.text and PANEL in flagged.text
        page = await client.get(f"/users/{ids[0]}/demo")
        assert page.status_code == 200 and PANEL in page.text
        # неизвестное действие — 404, но CSRF проверяется раньше
        assert (await client.post(f"/users/{ids[0]}/demo/advance", data={})).status_code == 403
        assert (await client.post(f"/users/{ids[0]}/demo/advance", data={"csrf_token": csrf})).status_code == 404
        assert (await client.get("/users/987654/demo")).status_code == 404
    # реестр собран из сценариев демо-сервиса и «Следующего дня»
    assert {"new_student", "week_close", "expired", "stage_end", "next_day"} <= set(demo.sync_actions())


async def test_demo_route_needs_login(session_factory, settings, clock, ids):
    await mark_demo(session_factory, ids[0])
    app = create_app(settings=settings.model_copy(update={"demo_mode": True}), session_factory=session_factory,
                     clock=clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        r = await c.get(f"/users/{ids[0]}/demo")
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
        assert (await c.post(f"/users/{ids[0]}/demo/x", data={"csrf_token": "x"})).status_code == 401


def test_demo_available_rule(settings):
    user = TelegramUser(telegram_id=1, is_demo=True)
    assert demo.demo_available(settings.model_copy(update={"demo_mode": True}), user) is True
    assert demo.demo_available(settings.model_copy(update={"demo_mode": False}), user) is False
    user.is_demo = False
    assert demo.demo_available(settings.model_copy(update={"demo_mode": True}), user) is False


async def test_demo_flag_toggle_is_saved_idempotent_and_needs_csrf(session_factory, settings, clock, ids):
    client, csrf = await make_client(session_factory, settings, clock, demo_mode=False)
    uid = ids[0]
    async with client:
        assert (await client.post(f"/users/{uid}/demo-flag", data={"value": "1"})).status_code == 403
        assert (await client.post(f"/users/{uid}/demo-flag", data={"value": "1", "csrf_token": "bad"})).status_code == 403
        assert await is_demo(session_factory, uid) is False
        for _ in range(2):  # повтор — тот же результат
            r = await client.post(f"/users/{uid}/demo-flag", data={"value": "1", "csrf_token": csrf})
            assert r.status_code == 303 and r.headers["location"].startswith(f"/users/{uid}?demo=1")
            assert await is_demo(session_factory, uid) is True
        assert "Пометка «демо» поставлена" in (await client.get(r.headers["location"].split("#")[0], follow_redirects=True)).text
        card = (await client.get(f"/users/{uid}?section=more", follow_redirects=True)).text
        assert "Снять пометку «демо»" in card and 'data-confirm="Снять пометку' in card
        for _ in range(2):
            r = await client.post(f"/users/{uid}/demo-flag", data={"value": "0", "csrf_token": csrf})
            assert await is_demo(session_factory, uid) is False
        assert "Пометка «демо» снята" in (await client.get(r.headers["location"].split("#")[0], follow_redirects=True)).text
        assert (await client.post("/users/987654/demo-flag", data={"value": "1", "csrf_token": csrf})).status_code == 404
        # список показывает метку
        await client.post(f"/users/{uid}/demo-flag", data={"value": "1", "csrf_token": csrf})
        assert 'class="badge demo"' in (await client.get("/users?tab=students")).text


async def test_demo_user_without_access_reaches_panel_from_the_row(session_factory, settings, clock):
    async with session_factory() as s:
        await create_admin(s, "anton", PASSWORD)
        user, _ = await register_user(s, TelegramIdentity(telegram_id=2009, first_name="Вика"),
                                      now=clock.now(), default_timezone="Europe/Moscow")
        uid = user.id
        await s.commit()
    await mark_demo(session_factory, uid)
    client, _ = await make_client(session_factory, settings, clock, demo_mode=True)
    async with client:
        assert f'href="/users/{uid}/demo"' in (await client.get("/users")).text
        assert PANEL in (await client.get(f"/users/{uid}/demo")).text
    client, _ = await make_client(session_factory, settings, clock, demo_mode=False)
    async with client:
        assert f'href="/users/{uid}/demo"' not in (await client.get("/users")).text
