import re
from asyncio import gather

import httpx
import pytest
from sqlalchemy import func, select, update

from natrium.admin.app import create_app
from natrium.models import AccessPeriod, AdminAiCall, AdminAuditEvent, AdminUser, BotText, ContentItem, DiaryAnalysisUsage
from natrium.services.admins import create_admin
from natrium.services.students import make_student
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.users import TelegramIdentity, register_user
from tests.test_admin import CSRF_RE, PASSWORD


@pytest.fixture
async def stage17(session_factory, settings, clock):
    async with session_factory() as session:
        admin = await create_admin(session, "operator", PASSWORD)
        students = []
        for telegram_id in (91001, 91002):
            user, _ = await register_user(
                session, TelegramIdentity(telegram_id, first_name="Синтетический профиль"),
                now=clock.now(), default_timezone="UTC",
            )
            students.append(user.id)
        session.add(BotText(key="test.audit", description="Синтетический шаблон", body="Исходный текст"))
        await session.commit()
    settings = settings.model_copy(update={
        "admin_login_max_failures": 2,
        "admin_login_window_seconds": 60,
        "demo_mode": True,
    })
    app = create_app(settings=settings, session_factory=session_factory, clock=clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://synthetic.test") as client:
        yield app, client, admin.id, students


async def sign_in(client, username="operator", password=PASSWORD):
    form = await client.get("/login")
    token = CSRF_RE.search(form.text).group(1)
    return await client.post("/login", data={"username": username, "password": password, "csrf_token": token})


async def set_role(session_factory, role):
    async with session_factory() as session:
        await session.execute(update(AdminUser).where(AdminUser.username == "operator").values(role=role))
        await session.commit()


def visitor(app, address: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(address, 54321), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="https://synthetic.test")


async def attempt(app, address: str, username: str = "operator", password: str = "ошибка") -> int:
    async with visitor(app, address) as client:
        return (await sign_in(client, username=username, password=password)).status_code


async def test_login_limit_by_peer_and_account_and_secure_cookies(stage17, clock):
    app, client, _, _ = stage17
    form = await client.get("/login")
    assert {"secure", "httponly", "samesite=lax"} <= {
        part.strip().lower() for part in form.headers["set-cookie"].split(";")
    }
    assert (await client.post("/login", data={"csrf_token": "другой"})).status_code == 403
    assert (await sign_in(client, password="ошибка")).status_code == 401
    assert (await sign_in(client, password="ошибка")).status_code == 401
    blocked = await sign_in(client)
    assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "60"
    assert (await sign_in(client, username="missing")).status_code == 429
    # чужие ошибки не закрывают вход с другого адреса
    assert await attempt(app, "192.0.2.44", password=PASSWORD) == 303
    assert await attempt(app, "192.0.2.44", username="missing") == 401
    clock.advance(seconds=60)
    response = await sign_in(client)
    cookie = next(c for c in response.headers.get_list("set-cookie") if c.startswith("natrium_admin="))
    assert response.status_code == 303
    assert {"secure", "httponly", "samesite=lax"} <= {part.strip().lower() for part in cookie.split(";")}
    clock.advance(hours=12)
    assert (await client.get("/users")).status_code == 303
    assert (await client.post("/logout", data={"csrf_token": "expired"})).status_code == 401


async def test_success_does_not_reset_peer_counter(stage17):
    app, _, _, _ = stage17
    assert await attempt(app, "192.0.2.1") == 401
    assert await attempt(app, "192.0.2.1", password=PASSWORD) == 303
    assert await attempt(app, "192.0.2.1") == 401
    assert await attempt(app, "192.0.2.1", password=PASSWORD) == 429


@pytest.mark.parametrize("username", ["operator", "missing"])
async def test_fifty_failures_close_login_for_known_and_unknown_alike(stage17, username):
    app, _, _, _ = stage17
    app.state.settings.admin_login_max_failures = 5
    for i in range(10):
        codes = [await attempt(app, f"198.51.100.{i}", username=username) for _ in range(5)]
        assert codes == [401] * 5
    assert await attempt(app, "203.0.113.1", username=username, password=PASSWORD) == 429
    assert await attempt(app, "203.0.113.1", username="another") == 401


async def test_ipv6_is_counted_by_64_and_mapped_ipv4_as_ipv4(stage17):
    app, _, _, _ = stage17
    assert await attempt(app, "2001:db8:1:1::1") == 401
    assert await attempt(app, "2001:db8:1:1:ffff::2") == 401
    assert await attempt(app, "2001:db8:1:1::3", password=PASSWORD) == 429
    assert await attempt(app, "2001:db8:1:2::1", password=PASSWORD) == 303
    assert await attempt(app, "::ffff:192.0.2.9") == 401
    assert await attempt(app, "192.0.2.9") == 401
    assert await attempt(app, "::ffff:192.0.2.9", password=PASSWORD) == 429
    assert await attempt(app, "::ffff:192.0.2.10", password=PASSWORD) == 303


@pytest.mark.parametrize("address", ["", "not an address", "fe80::1%eth0", "a\x00b"])
async def test_odd_peer_address_does_not_crash(stage17, address):
    app, _, _, _ = stage17
    assert await attempt(app, address) == 401


async def test_parallel_attempts_from_many_addresses_respect_account_limit(stage17):
    app, _, _, _ = stage17
    app.state.settings.admin_login_max_account_failures = 3
    codes = await gather(*(attempt(app, f"198.51.100.{i}") for i in range(6)))
    assert sorted(codes) == [401, 401, 401, 429, 429, 429]


async def test_parallel_failed_logins_share_limit_across_connections(stage17):
    app, _, _, _ = stage17

    async def try_once():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://synthetic.test") as c:
            return (await sign_in(c, password="invalid")).status_code

    assert sorted(await gather(*(try_once() for _ in range(4)))) == [401, 401, 429, 429]


@pytest.mark.parametrize(("role", "allowed"), [
    ("future_role", set()),
    ("support", {"students"}),
    ("catalog_editor", {"catalog"}),
])
async def test_permissions_for_existing_session(stage17, session_factory, role, allowed):
    _, client, _, students = stage17
    assert (await sign_in(client)).status_code == 303
    original = await client.get("/users")
    assert original.status_code == 200
    token = CSRF_RE.search(original.text).group(1)
    await set_role(session_factory, role)
    for permission, path in [
        ("students", "/users"), ("students", "/users?tab=students"), ("students", "/surveys"),
        ("catalog", "/catalog/levels"), ("catalog", "/catalog/texts?section=other"),
    ]:
        assert (await client.get(path)).status_code == (200 if permission in allowed else 403), path
    for student in students:
        for path in (f"/users/{student}/student", f"/users/{student}/term", f"/users/{student}/remove",
                     f"/users/{student}/demo-flag", f"/users/{student}/demo/next_day"):
            response = await client.post(path, data={"csrf_token": token})
            assert response.status_code == 403
    catalog_write = await client.post("/catalog/levels/1", data={"csrf_token": token})
    assert catalog_write.status_code == (422 if "catalog" in allowed else 403)
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(AdminAuditEvent)) == 0
        assert await session.scalar(select(func.count()).select_from(AccessPeriod)) == 0


async def test_access_audit_rolls_back_and_deletion_keeps_only_technical_data(stage17, session_factory, clock, settings):
    _, client, admin_id, (student, another) = stage17
    async with session_factory() as session:
        await make_student(session, another, now=clock.now(), ends_at=None, admin_id=admin_id, settings=settings)
        assert await session.scalar(select(func.count()).select_from(AdminAuditEvent)) == 1
        await session.rollback()
    assert (await sign_in(client)).status_code == 303
    csrf = CSRF_RE.search((await client.get("/users")).text).group(1)
    form = {"csrf_token": csrf, "mode": "forever"}
    assert "done=student" in (await client.post(f"/users/{student}/student", data=form)).headers["location"]
    assert "done=already" in (await client.post(f"/users/{student}/student", data=form)).headers["location"]

    page = await client.get("/catalog/texts?section=other")
    before = re.search(r'name="orig:test.audit" value="([^"]*)"', page.text).group(1)
    edit = {
        "csrf_token": csrf, "stamp:test.audit": re.search(r'name="stamp:test.audit" value="([^"]+)"', page.text).group(1),
        "orig:test.audit": before, "body:test.audit": "Вымышленный новый текст",
    }
    url = "/catalog/texts?section=other"
    assert (await client.post(url, data=edit)).status_code == 303
    assert "saved=0" in (await client.post(url, data=edit)).headers["location"]
    assert (await client.post(url, data={**edit, "body:test.audit": "Конфликт"})).status_code == 409

    async with session_factory() as session:
        audit = (await session.scalars(select(AdminAuditEvent).order_by(AdminAuditEvent.id))).all()
        assert [(a.actor_id, a.action, a.object_key, a.user_id, a.created_at) for a in audit] == [
            (admin_id, "access.grant", str(await session.scalar(select(AccessPeriod.id))), student, clock.now()),
            (admin_id, "catalog.text.update", "test.audit", None, clock.now()),
        ]
        assert set(AdminAuditEvent.__table__.c.keys()) == {"id", "actor_id", "action", "object_key", "user_id", "created_at"}
        session.add(DiaryAnalysisUsage(user_id=student, day=clock.now().date(), count=3))
        session.add(AdminAiCall(day=clock.now().date(), kind="recognition", state="failed", model="synthetic-model"))
        token = await request_deletion(session, student, clock)
        assert token and await resolve_deletion(session, student, token, clock, confirm=True, default_timezone="UTC")
        await session.commit()

    async with session_factory() as session:
        assert (await session.scalars(select(AdminAuditEvent.action))).all() == ["catalog.text.update"]
        assert await session.scalar(select(func.count()).select_from(AccessPeriod)) == 1
        assert await session.scalar(select(func.count()).select_from(AdminAiCall)) == 1
        assert await session.scalar(select(DiaryAnalysisUsage.count)) == 3
    found = (await client.get("/users?q=Синтетический")).text
    assert f'id="user-{student}"' not in found and f'id="user-{another}"' in found


async def test_ai_usage_section_is_gone_and_student_diary_stays_private(stage17):
    _, client, _, (student, _) = stage17
    assert (await sign_in(client)).status_code == 303
    assert "Использование AI" not in (await client.get("/users")).text
    for path in ("/ai-usage", f"/users/{student}/diary", f"/users/{student}/nutrition",
                 f"/api/diary/entries?user_id={student}"):
        assert (await client.get(path)).status_code == 404


async def test_catalog_audit_respects_stage18_link_validation(stage17, session_factory):
    _, client, actor_id, _ = stage17
    async with session_factory.begin() as session:
        item = ContentItem(
            key="synthetic-post", title="Вымышленный материал", topic="onboarding", role="onboarding",
            source_type="telegram_post", status="preparing",
        )
        session.add(item)
        await session.flush()
        item_id = item.id
    assert (await sign_in(client)).status_code == 303
    path = f"/catalog/content/shelf/hidden/{item_id}"
    page = await client.get("/catalog/content?shelf=hidden")
    form = {
        "csrf_token": re.search(r'data-csrf="([^"]+)"', page.text).group(1),
        "updated_at": re.search(rf'data-material="{item_id}"[^>]*?data-stamp="([^"]+)"', page.text).group(1),
        "title": "Новый заголовок", "status": "ready",
    }
    assert (await client.post(path, data={**form, "url": "https://t.me/synthetic_channel/0"})).status_code == 422
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(AdminAuditEvent)) == 0
    accepted = {**form, "url": "https://t.me/synthetic_channel/17"}
    assert (await client.post(path, data=accepted)).json()["changed"]
    assert not (await client.post(path, data=accepted)).json()["changed"]
    async with session_factory() as session:
        saved = await session.get(ContentItem, item_id)
        event = (await session.scalars(select(AdminAuditEvent))).one()
        assert saved.url == accepted["url"]
        assert (event.actor_id, event.action, event.object_key, event.user_id) == (
            actor_id, "catalog.content.update", str(item_id), None,
        )
