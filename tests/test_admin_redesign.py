"""QA coverage for redesigned admin routes and their packaged static assets."""

from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from natrium.admin.app import create_app
from natrium.models import Assignment, Checklist, Level
from natrium.services.access import open_period
from natrium.services.admins import create_admin
from tests.test_admin import CSRF_RE, PASSWORD
from natrium.services.users import TelegramIdentity, register_user


@pytest.fixture
async def client(session_factory, settings, clock):
    async with session_factory() as session:
        await create_admin(session, "redesign-qa", PASSWORD)
        await session.commit()
    app = create_app(settings=settings, session_factory=session_factory, clock=clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as test_client:
        yield test_client


async def login(client):
    page = await client.get("/login")
    token = CSRF_RE.search(page.text).group(1)
    response = await client.post(
        "/login", data={"username": "redesign-qa", "password": PASSWORD, "csrf_token": token}
    )
    assert response.status_code == 303
    return CSRF_RE.search((await client.get("/users")).text).group(1)


async def test_admin_static_assets_are_served(client):
    static_dir = Path(__file__).resolve().parents[1] / "natrium" / "admin" / "static"
    files = sorted(path for path in static_dir.iterdir() if path.is_file())
    required = {
        "admin.css", "admin.js", "catalog.css", "catalog.js", "students.css", "people.css", "people.js",
        "logo.svg", "sport.svg", "nav-challenges.svg", "nav-circle.svg", "nav-content.svg",
        "nav-levels.svg", "nav-surveys.svg", "nav-texts.svg", "nav-users.svg",
        "manrope-latin-wght-normal.woff2", "manrope-cyrillic-wght-normal.woff2",
        "unbounded-latin-wght-normal.woff2", "unbounded-cyrillic-wght-normal.woff2",
    }

    assert required <= {path.name for path in files}
    for path in files:
        response = await client.get(f"/static/{path.name}")
        assert response.status_code == 200, path.name
        assert response.content, path.name
        assert response.headers.get("x-content-type-options") == "nosniff", path.name
        assert response.headers.get("cache-control") == "no-cache", path.name  # после обновления браузер сверит версию


async def test_catalog_filter_query_edges_are_bounded_and_safe(world, client):
    await login(client)
    oversized_level = "9" * 50

    # старый адрес списка с фильтрами ведёт на полку; мусор в фильтрах страницу не ломает
    page = await client.get(
        "/catalog/content?topic=unknown&status=unknown&role=unknown"
        f"&level={oversized_level}&page=1", follow_redirects=True,
    )
    assert page.status_code == 404
    assert (await client.get("/catalog/content?topic=unknown&page=0", follow_redirects=True)).status_code == 200
    assert (await client.get(f"/catalog/content?shelf=sleep&item={oversized_level}")).status_code == 200


async def test_old_readiness_address_shows_the_whole_list(world, client):
    await login(client)
    page = await client.get("/catalog/levels?readiness=unknown&direction=unknown")

    assert page.status_code == 200
    assert page.text == (await client.get("/catalog/levels?direction=nutrition")).text
    assert (await client.get("/catalog/levels?direction=nutrition&readiness=ready")).text == page.text
    assert 'id="level-' in page.text and 'aria-current="page"' in page.text
    for title in ("Питание", "Сон", "Активность"):
        assert title in page.text


async def test_catalog_levels_default_to_first_direction_and_open_editor(world, client, session_factory):
    await login(client)
    for path in ("/catalog/levels", "/catalog/levels?direction=unknown"):
        response = await client.get(path)
        assert response.status_code == 200
        assert 'id="level-' in response.text
        assert "Выбери направление" not in response.text

    async with session_factory() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
    response = await client.get("/catalog/levels?direction=nutrition")
    assert response.status_code == 200
    assert f'class="lv-title" href="/catalog/levels/{level.id}?direction=nutrition"' in response.text
    assert f'href="/catalog/content?shelf=level-{level.id}"' in response.text
    assert 'href="/catalog/levels/new?direction=nutrition"' in response.text
    assert 'name="target_position"' not in response.text
    assert 'name="expected_position"' not in response.text


async def test_catalog_level_students_are_active_only_and_require_students_read(world, client, session_factory, settings):
    async with session_factory() as session:
        active = await _user(session, world.clock, 72041, "Текущий Ученик", "current_level_qa")
        closed = await _user(session, world.clock, 72042, "Закрытый Ученик", "closed_level_qa")
        non_active = [
            await _user(session, world.clock, telegram_id, name, f"{status}_level_qa")
            for telegram_id, name, status in (
                (72043, "Черновик Ученик", "setup"), (72044, "Запланированный Ученик", "scheduled"),
                (72045, "Отложенный Ученик", "deferred"),
            )
        ]
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        session.add_all([
            Assignment(user_id=active.id, direction_code="nutrition", level_id=level.id,
                       level_snapshot={}, status="active"),
            Assignment(user_id=closed.id, direction_code="nutrition", level_id=level.id,
                       level_snapshot={}, status="closed"),
            *[
                Assignment(user_id=user.id, direction_code="nutrition", level_id=level.id,
                           level_snapshot={}, status=status)
                for user, status in zip(non_active, ("setup", "scheduled", "deferred"))
            ],
        ])
        await session.commit()
        active_id = active.id
    await login(client)
    page = (await client.get("/catalog/levels?direction=nutrition")).text
    start = page.index(f'id="level-{level.id}"')
    students_start = page.index('<details class="catalog-students">', start)
    end = page.index("</details>", students_start) + len("</details>")
    card = page[students_start:end]
    assert '<details class="catalog-students">' in card
    assert f'href="/users/{active_id}">Текущий Ученик <span class="muted">@current_level_qa</span>' in card
    assert "<summary>1 ученик</summary>" in card
    for name in ("Закрытый Ученик", "Черновик Ученик", "Запланированный Ученик", "Отложенный Ученик"):
        assert name not in card
    for username in ("closed_level_qa", "setup_level_qa", "scheduled_level_qa", "deferred_level_qa"):
        assert username not in card

    async with session_factory() as session:
        await create_admin(session, "catalog-no-students", PASSWORD, role="catalog_editor")
        await session.commit()
    restricted_app = create_app(settings=settings, session_factory=session_factory, clock=world.clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restricted_app), base_url="http://testserver") as editor:
        login_page = await editor.get("/login")
        token = CSRF_RE.search(login_page.text).group(1)
        assert (await editor.post("/login", data={
            "username": "catalog-no-students", "password": PASSWORD, "csrf_token": token,
        })).status_code == 303
        restricted = await editor.get("/catalog/levels?direction=nutrition")
        assert restricted.status_code == 200
        assert "Текущий Ученик" not in restricted.text and "current_level_qa" not in restricted.text
        assert 'class="catalog-students"' not in restricted.text


async def _user(session, clock, telegram_id, first_name, username=None):
    user, _ = await register_user(
        session, TelegramIdentity(telegram_id=telegram_id, first_name=first_name, username=username),
        now=clock.now(), default_timezone="UTC",
    )
    return user


async def test_access_action_keeps_encoded_search_and_page(client, session_factory, clock):
    query = "qa+name &/%"
    async with session_factory() as session:
        user_id = (await _user(session, clock, 72011, query, "return_qa")).id
        await session.commit()

    csrf = await login(client)
    response = await client.post(f"/users/{user_id}/student", data={
        "csrf_token": csrf, "mode": "forever", "q": query, "tab": "users", "page": "7",
    })
    assert response.status_code == 303
    params = parse_qs(urlsplit(response.headers["location"]).query)
    assert params["q"] == [query] and params["page"] == ["7"] and params["done"] == ["student"]
    page = await client.get(response.headers["location"])
    assert 'value="qa+name &amp;/%"' in page.text


async def test_profile_stage_path(client, session_factory, clock):
    async with session_factory() as session:
        user = await _user(session, clock, 72021, "Stage QA", "stage_qa")
        await open_period(session, user.id, starts_at=clock.now())
        session.add(Checklist(
            user_id=user.id, report_date=clock.now().date(), mode="evening_today", timezone="UTC",
            scheduled_for=clock.now(), deadline_at=clock.now() + timedelta(days=1), program_day_index=29,
            program_week=5, week_day=1, chat_id=user.telegram_id,
        ))
        user_id = user.id
        await session.commit()

    await login(client)
    middle = (await client.get(f"/users/{user_id}")).text
    assert middle.count('<li class="is-done"') == 1 and middle.count('<li class="is-current"') == 1
    assert middle.count('<li class="is-next"') == 3 and "этап 2 «Баланс»" in middle

    async with session_factory() as session:
        checklist = await session.scalar(select(Checklist).where(Checklist.user_id == user_id))
        checklist.program_week = 19
        checklist.program_day_index = 127
        await session.commit()
    finished = (await client.get(f"/users/{user_id}")).text
    assert "этапы завершены" in finished and finished.count('<li class="is-done"') == 5
