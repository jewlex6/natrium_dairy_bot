from asyncio import gather
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select, update

from natrium.admin.app import create_app
from natrium.models import AccessPeriod, AdminAiCall, AdminAuditEvent, AdminUser, BotText, ContentItem, DiaryAnalysisUsage
from natrium.services.admin_queries import ai_usage_report
from natrium.services.admin_students import grant_student_access
from natrium.services.admins import create_admin
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.users import TelegramIdentity, register_user
from tests.test_admin import CSRF_RE, PASSWORD
from tests.test_admin_web import STAMP_RE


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
        "admin_ai_daily_budget_usd": Decimal("1.25"),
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
    assert (await client.get("/ai-usage")).status_code == 303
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
    ("ai_observer", {"ai"}),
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
        ("catalog", "/catalog/levels"), ("catalog", "/catalog/texts/test.audit"), ("ai", "/ai-usage"),
    ]:
        assert (await client.get(path)).status_code == (200 if permission in allowed else 403), path
    for student in students:
        for path in (f"/users/{student}/access", f"/users/{student}/demo-flag", f"/users/{student}/demo/next_day"):
            response = await client.post(path, data={"csrf_token": token, "request_key": "synthetic-key-0001"})
            assert response.status_code == 403
    catalog_write = await client.post("/catalog/levels/999999/move", data={"csrf_token": token})
    assert catalog_write.status_code == (404 if "catalog" in allowed else 403)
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

    text_form = await client.get("/catalog/texts/test.audit")
    edit = {"csrf_token": csrf, "updated_at": STAMP_RE.search(text_form.text).group(1), "body": "Вымышленный новый текст"}
    assert (await client.post("/catalog/texts/test.audit", data=edit)).status_code == 303
    assert "same=1" in (await client.post("/catalog/texts/test.audit", data=edit)).headers["location"]
    assert (await client.post("/catalog/texts/test.audit", data={**edit, "body": "Конфликт"})).status_code == 409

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


async def test_ai_usage_separates_attempts_successes_and_known_cost(stage17, session_factory, clock):
    _, client, _, (student, _) = stage17
    day = clock.now().date()
    async with session_factory() as session:
        session.add_all([
            DiaryAnalysisUsage(user_id=student, day=day, count=5),
            DiaryAnalysisUsage(user_id=student, day=day - timedelta(days=1), count=99),
            AdminAiCall(day=day, kind="recognition", state="succeeded", model="synthetic-a", cost_usd=Decimal("0.25")),
            AdminAiCall(day=day, kind="transcription", state="failed", model="synthetic-b", cost_usd=Decimal("1")),
            AdminAiCall(day=day, kind="transcription", state="failed", model="synthetic-b"),
        ])
        await session.commit()
        report = await ai_usage_report(session, day, Decimal("1.25"))
        assert (report.attempts, report.successes, report.known_cost, report.unpriced_calls) == (5, 1, Decimal("1.25"), 1)
        assert [(row.kind, row.state, row.model, row.calls, row.priced_calls) for row in report.rows] == [
            ("recognition", "succeeded", "synthetic-a", 1, 1),
            ("transcription", "failed", "synthetic-b", 2, 1),
        ]
        assert report.budget_reached
        historical = await ai_usage_report(session, day - timedelta(days=1), Decimal("1.25"))
        assert historical.attempts == 99 and historical.successes is None and historical.known_cost is None
        assert not historical.budget_reached

    assert (await sign_in(client)).status_code == 303
    page = await client.get("/ai-usage")
    assert page.status_code == 200 and "Подтверждённые расходы достигли суточного бюджета" in page.text
    assert '<a href="/ai-usage" aria-current="page">Использование AI</a>' in page.text
    assert 'role="table" aria-label="Вызовы AI"' in page.text
    assert '<span class="mobile-label" aria-hidden="true">Модель</span>synthetic-b' in page.text
    assert "synthetic-b" in page.text and "91001" not in page.text
    quota_only = (await client.get("/ai-usage", params={"day": day - timedelta(days=1)})).text
    assert "нет данных" in quota_only and "За эту дату доступны только данные квоты." in quota_only
    assert 'aria-label="Вызовы AI"' not in quota_only
    for path in (f"/users/{student}/diary", f"/users/{student}/nutrition", f"/api/diary/entries?user_id={student}"):
        assert (await client.get(path)).status_code == 404


async def test_catalog_audit_respects_stage18_link_validation(stage17, session_factory):
    _, client, actor_id, _ = stage17
    async with session_factory.begin() as session:
        item = ContentItem(
            key="synthetic-post", title="Вымышленный материал", topic="nutrition", role="deep",
            source_type="telegram_post", status="preparing",
        )
        session.add(item)
        await session.flush()
        item_id = item.id
    assert (await sign_in(client)).status_code == 303
    path = f"/catalog/content/{item_id}"
    page = await client.get(path)
    form = {
        "csrf_token": CSRF_RE.search(page.text).group(1), "updated_at": STAMP_RE.search(page.text).group(1),
        "title": "Новый заголовок", "status": "ready", "position": "1",
    }
    assert (await client.post(path, data={**form, "url": "https://t.me/synthetic_channel/0"})).status_code == 422
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(AdminAuditEvent)) == 0
    accepted = {**form, "url": "https://t.me/synthetic_channel/17"}
    assert (await client.post(path, data=accepted)).status_code == 303
    assert "same=1" in (await client.post(path, data=accepted)).headers["location"]
    async with session_factory() as session:
        saved = await session.get(ContentItem, item_id)
        event = (await session.scalars(select(AdminAuditEvent))).one()
        assert saved.url == accepted["url"]
        assert (event.actor_id, event.action, event.object_key, event.user_id) == (
            actor_id, "catalog.content.update", str(item_id), None,
        )
