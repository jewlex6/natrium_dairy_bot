import re
from asyncio import gather

import httpx
import pytest
from sqlalchemy import func, select, update

from natrium.admin.app import create_app
from natrium.models import AccessPeriod, AdminAiCall, AdminAuditEvent, AdminUser, BotText, ContentItem, DiaryAnalysisUsage
from natrium.services.admin_students import grant_student_access
from natrium.services.admins import create_admin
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
    transport = httpx.ASGITransport(app=app, client=("192.0.2.44", 54321))
    async with httpx.AsyncClient(transport=transport, base_url="https://synthetic.test") as other:
        assert (await sign_in(other)).status_code == 429
        assert (await sign_in(other, username="missing")).status_code == 401
    clock.advance(seconds=60)
    response = await sign_in(client)
    cookie = next(c for c in response.headers.get_list("set-cookie") if c.startswith("natrium_admin="))
    assert response.status_code == 303
    assert {"secure", "httponly", "samesite=lax"} <= {part.strip().lower() for part in cookie.split(";")}
    clock.advance(hours=12)
    assert (await client.get("/users")).status_code == 303
    assert (await client.post("/logout", data={"csrf_token": "expired"})).status_code == 401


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
        ("students", "/users"), ("students", f"/users/{students[0]}"), ("students", "/surveys"),
        ("catalog", "/catalog/levels"), ("catalog", "/catalog/texts?section=other"),
    ]:
        assert (await client.get(path)).status_code == (200 if permission in allowed else 403), path
    for student in students:
        for path in (f"/users/{student}/access", f"/users/{student}/demo-flag", f"/users/{student}/demo/next_day"):
            response = await client.post(path, data={"csrf_token": token, "request_key": "synthetic-key-0001"})
            assert response.status_code == 403
    catalog_write = await client.post("/catalog/levels/1", data={"csrf_token": token})
    assert catalog_write.status_code == (422 if "catalog" in allowed else 403)
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(AdminAuditEvent)) == 0
        assert await session.scalar(select(func.count()).select_from(AccessPeriod)) == 0


async def test_access_audit_rolls_back_and_deletion_keeps_only_technical_data(stage17, session_factory, clock):
    _, client, admin_id, (student, another) = stage17
    async with session_factory() as session:
        await grant_student_access(
            session, user_id=another, request_key="synthetic-rollback-001", now=clock.now(), days=28, admin_id=admin_id,
        )
        assert await session.scalar(select(func.count()).select_from(AdminAuditEvent)) == 1
        await session.rollback()
    assert (await sign_in(client)).status_code == 303
    card = await client.get(f"/users/{student}")
    csrf = CSRF_RE.search(card.text).group(1)
    form = {"csrf_token": csrf, "request_key": "synthetic-access-key-001", "return_to": "card"}
    first = await client.post(f"/users/{student}/access", data=form)
    assert "done=" in first.headers["location"]
    assert "dup=1" in (await client.post(f"/users/{student}/access", data=form)).headers["location"]
    assert "error=" in (await client.post(f"/users/{another}/access", data=form)).headers["location"]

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
    assert "Синтетический профиль" not in (await client.get(f"/users/{student}")).text
    assert "Синтетический профиль" in (await client.get(f"/users/{another}")).text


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
