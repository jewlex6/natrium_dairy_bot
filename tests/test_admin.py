import re
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select

from natrium.admin.app import create_app
from natrium.models import AccessPeriod, AdminUser
from natrium.services.admins import create_admin
from natrium.services.users import TelegramIdentity, register_user

PASSWORD = "correct horse battery"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
KEY_RE = re.compile(r'name="request_key" value="([^"]+)"')


@pytest.fixture
async def app(session_factory, settings, clock):
    async with session_factory() as s:
        await create_admin(s, "anton", PASSWORD)
        for i, (name, uname) in enumerate([("Аня", "anya"), ("Боря <script>", "borya")], start=1):
            await register_user(s, TelegramIdentity(telegram_id=1000 + i, first_name=name, username=uname),
                                now=clock.now(), default_timezone="Europe/Moscow")
        await s.commit()
    return create_app(settings=settings, session_factory=session_factory, clock=clock)


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        yield c


async def login(client, password=PASSWORD):
    page = await client.get("/login")
    token = CSRF_RE.search(page.text).group(1)
    return await client.post("/login", data={"username": "anton", "password": password, "csrf_token": token, "next": "/users"})


async def periods(session_factory) -> int:
    async with session_factory() as s:
        return await s.scalar(select(func.count()).select_from(AccessPeriod))


async def test_unauthenticated_is_refused(client, session_factory):
    r = await client.get("/users")
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=/users")
    r = await client.post("/users/1/access", data={"csrf_token": "x", "request_key": "k" * 20})
    assert r.status_code == 401
    assert await periods(session_factory) == 0
    client.cookies.set("natrium_admin", "forged-token")
    r = await client.get("/users")
    assert r.status_code == 303


async def test_login_requires_csrf_and_password(client):
    await client.get("/login")
    r = await client.post("/login", data={"username": "anton", "password": PASSWORD, "csrf_token": "wrong"})
    assert r.status_code == 403
    r = await login(client, password="wrong password!")
    assert r.status_code == 401 and "Неверный логин или пароль" in r.text
    r = await login(client)
    assert r.status_code == 303 and r.headers["location"] == "/users"
    page = await client.get("/users")
    assert page.status_code == 200 and "Аня" in page.text
    assert "Боря &lt;script&gt;" in page.text and "<script>" not in page.text
    assert page.headers["cache-control"] == "no-store" and page.headers["x-frame-options"] == "DENY"


async def test_open_redirect_is_blocked(client):
    page = await client.get("/login?next=//evil.example")
    token = CSRF_RE.search(page.text).group(1)
    r = await client.post("/login", data={"username": "anton", "password": PASSWORD, "csrf_token": token,
                                          "next": "//evil.example"})
    assert r.headers["location"] == "/users"


def _row(html: str, user_id: int) -> str:
    start = html.index(f'id="user-{user_id}"')
    return html[start:html.index("</details>", start) + len("</details>")]


async def test_grant_extend_renew_via_site(client, session_factory, clock):
    await login(client)
    page = (await client.get("/users")).text
    csrf = CSRF_RE.search(page).group(1)
    key = KEY_RE.search(_row(page, 1)).group(1)

    # без CSRF и с чужим токеном — отказ
    assert (await client.post("/users/1/access", data={"request_key": key})).status_code == 403
    assert (await client.post("/users/1/access", data={"request_key": key, "csrf_token": "bad"})).status_code == 403
    assert await periods(session_factory) == 0

    # выдача
    r = await client.post("/users/1/access", data={"request_key": key, "csrf_token": csrf})
    assert r.status_code == 303 and "done=" in r.headers["location"]
    page = (await client.get(r.headers["location"])).text
    assert "Доступ выдан на 28 дн." in page and "активен" in _row(page, 1)

    # повтор той же формы (двойной клик / повторная отправка) — второго периода нет
    r = await client.post("/users/1/access", data={"request_key": key, "csrf_token": csrf})
    assert "dup=1" in r.headers["location"]
    assert "Повторный запрос" in (await client.get(r.headers["location"])).text
    assert await periods(session_factory) == 1

    # продление активного новой формой
    page = (await client.get("/users")).text
    assert "Продлить на 28 дн." in _row(page, 1)
    key2 = KEY_RE.search(_row(page, 1)).group(1)
    await client.post("/users/1/access", data={"request_key": key2, "csrf_token": csrf})
    async with session_factory() as s:
        ps = (await s.scalars(select(AccessPeriod).order_by(AccessPeriod.id))).all()
        assert [p.kind for p in ps] == ["grant", "extend"]
        assert ps[1].starts_at == ps[0].ends_at and ps[1].ends_at == clock.now() + timedelta(days=56)
        admin_id = await s.scalar(select(AdminUser.id))
        assert all(p.granted_by_admin_id == admin_id for p in ps)

    # истёк → возобновление (админская сессия за 60 дней тоже истекла — входим заново)
    clock.advance(days=60)
    assert (await client.get("/users")).status_code == 303
    await login(client)
    page = (await client.get("/users")).text
    csrf = CSRF_RE.search(page).group(1)
    assert "истёк" in _row(page, 1) and "Возобновить" in _row(page, 1)
    key3 = KEY_RE.search(_row(page, 1)).group(1)
    r = await client.post("/users/1/access", data={"request_key": key3, "csrf_token": csrf})
    assert "Доступ возобновлён" in (await client.get(r.headers["location"])).text
    async with session_factory() as s:
        last = await s.scalar(select(AccessPeriod).order_by(AccessPeriod.id.desc()))
        assert last.kind == "renew" and last.starts_at == clock.now()


async def test_search(client):
    await login(client)
    assert "Аня" in (await client.get("/users?q=anya")).text
    page = (await client.get("/users?q=1002")).text
    assert "Боря" in page and "Аня" not in page
    assert "Никого не нашли" in (await client.get("/users?q=nobody")).text


async def test_logout_invalidates_session(client):
    await login(client)
    page = (await client.get("/users")).text
    csrf = CSRF_RE.search(page).group(1)
    cookie = client.cookies.get("natrium_admin")
    r = await client.post("/logout", data={"csrf_token": csrf})
    assert r.status_code == 303
    client.cookies.set("natrium_admin", cookie)
    r = await client.get("/users")
    assert r.status_code == 303  # старый токен больше не действует


async def test_session_expires(client, clock):
    await login(client)
    clock.advance(hours=13)
    assert (await client.get("/users")).status_code == 303


async def test_bootstrap_admin_from_env(session_factory, settings, clock):
    from pydantic import SecretStr

    s2 = settings.model_copy(update={"bootstrap_admin_username": "first",
                                     "bootstrap_admin_password": SecretStr("first-password-123")})
    app = create_app(settings=s2, session_factory=session_factory, clock=clock)
    async with app.router.lifespan_context(app):
        pass
    async with app.router.lifespan_context(app):  # второй старт не создаёт дубль
        pass
    async with session_factory() as s:
        assert [a.username for a in (await s.scalars(select(AdminUser))).all()] == ["first"]


async def test_healthz_is_public_and_has_no_data(client):
    r = await client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
