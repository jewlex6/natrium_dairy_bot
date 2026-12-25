"""QA coverage for redesigned admin routes and their packaged static assets."""

from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from sqlalchemy import func, select

from natrium.admin.app import create_app
from natrium.models import AccessPeriod, Assignment, Checklist, Level, TelegramUser
from natrium.services.admin_queries import student_access_counts
from natrium.services.admin_students import list_students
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


async def test_student_list_cards_are_closed_compact_and_role_gated(client, session_factory, settings, clock):
    async with session_factory() as session:
        first = await _user(session, clock, 72031, "Карточка Первая", "first_card")
        second = await _user(session, clock, 72032, "Карточка Вторая", "second_card")
        ids = (first.id, second.id)
        await session.commit()

    await login(client)
    query = urlencode({"q": "Карточка", "access": "none", "page": 1})
    response = await client.get(f"/users?{query}")
    assert response.status_code == 200
    html = response.text
    for user_id, name in zip(ids, ("Карточка Первая", "Карточка Вторая")):
        start = html.index(f'<details id="user-{user_id}"')
        end = html.index("</details>", start) + len("</details>")
        card = html[start:end]
        assert " open" not in card[:card.index(">")]
        assert "open" not in card[:card.index("</summary>")]
        assert name in card[:card.index("</summary>")]
        assert 'class="badge none">не выдан</span>' in card[:card.index("</summary>")]
        assert f'href="/users/{user_id}?q=%D0%9A%D0%B0%D1%80%D1%82%D0%BE%D1%87%D0%BA%D0%B0&amp;access=none"' in card
        assert f'action="/users/{user_id}/access"' in card
        assert card.index("</summary>") < card.index(f'action="/users/{user_id}/access"')
        assert "<button" in card[card.index(f'action="/users/{user_id}/access"'):]

    # A support account can read student lists but cannot change access.
    async with session_factory() as session:
        await create_admin(session, "redesign-support", PASSWORD, role="support")
        await session.commit()
    support_app = create_app(settings=settings, session_factory=session_factory, clock=clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=support_app), base_url="http://testserver") as support:
        page = await support.get("/login")
        token = CSRF_RE.search(page.text).group(1)
        logged = await support.post("/login", data={
            "username": "redesign-support", "password": PASSWORD, "csrf_token": token,
        })
        assert logged.status_code == 303
        restricted = await support.get("/users")
        assert restricted.status_code == 200
        for user_id in ids:
            start = restricted.text.index(f'<details id="user-{user_id}"')
            end = restricted.text.index("</details>", start) + len("</details>")
            card = restricted.text[start:end]
            assert f'action="/users/{user_id}/access"' not in card
            assert 'class="student-profile-link"' in card


async def test_admin_static_assets_are_served(client):
    static_dir = Path(__file__).resolve().parents[1] / "natrium" / "admin" / "static"
    files = sorted(path for path in static_dir.iterdir() if path.is_file())
    required = {
        "admin.css", "admin.js", "catalog.css", "catalog.js", "students.css", "students.js",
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


async def test_student_access_counts_empty_data(session, clock):
    assert await student_access_counts(session, clock.now()) == {
        "active": 0, "expired": 0, "none": 0, "all": 0,
    }


async def test_student_access_counts_states_periods_search_and_pagination(session_factory, clock):
    now = clock.now()
    async with session_factory() as session:
        active = await _user(session, clock, 72001, "Active", "active_qa")
        expired = await _user(session, clock, 72002, "Expired", "expired_qa")
        none = await _user(session, clock, 72003, "No Period", "none_qa")
        multi = await _user(session, clock, 72004, "Multi Period", "multi_qa")
        session.add_all([
            AccessPeriod(user_id=active.id, starts_at=now, ends_at=now + timedelta(days=2), days=2,
                         kind="grant", request_key="qa-count-active-0001"),
            AccessPeriod(user_id=expired.id, starts_at=now - timedelta(days=3), ends_at=now, days=3,
                         kind="grant", request_key="qa-count-expired-01"),
            AccessPeriod(user_id=multi.id, starts_at=now - timedelta(days=8), ends_at=now - timedelta(days=4),
                         days=4, kind="grant", request_key="qa-count-multi-old01"),
            AccessPeriod(user_id=multi.id, starts_at=now - timedelta(days=1), ends_at=now + timedelta(days=5),
                         days=6, kind="renew", request_key="qa-count-multi-new01"),
        ])
        await session.commit()

        counts = await student_access_counts(session, now)
        assert counts == {"active": 2, "expired": 1, "none": 1, "all": 4}
        # The two periods for one user still represent one active student.
        assert counts["all"] == await session.scalar(select(func.count()).select_from(TelegramUser))

        by_page = {}
        for page in range(1, 5):
            found = await list_students(session, now, page=page, page_size=1)
            assert found.total == counts["all"]
            row = found.rows[0]
            by_page[row.user.id] = row.access.state
        assert by_page == {
            active.id: "active", expired.id: "expired", none.id: "none", multi.id: "active",
        }
        assert {
            "active": sum(state == "active" for state in by_page.values()),
            "expired": sum(state == "expired" for state in by_page.values()),
            "none": sum(state == "none" for state in by_page.values()),
            "all": len(by_page),
        } == counts

        searched = await student_access_counts(session, now, q="multi_qa")
        first_page = await list_students(session, now, q="multi_qa", page=1, page_size=1)
        assert searched == {"active": 1, "expired": 0, "none": 0, "all": 1}
        assert first_page.total == searched["all"] and first_page.rows[0].user.id == multi.id


async def test_card_return_preserves_encoded_student_filters(client, session_factory, clock):
    query = "qa+name &/%"
    async with session_factory() as session:
        user = await _user(session, clock, 72011, "Return", "return_qa")
        user_id = user.id
        await session.commit()

    csrf = await login(client)
    card = await client.get(f"/users/{user_id}?{urlencode({'q': query, 'access': 'expired', 'page': 7})}")
    assert card.status_code == 200
    for expected in ('name="access" value="expired"', 'name="page" value="7"',
                     'name="q" value="qa+name &amp;/%"'):
        assert expected in card.text

    response = await client.post(f"/users/{user_id}/access", data={
        "csrf_token": csrf, "request_key": "qa-return-key-0000001", "return_to": "card",
        "q": query, "access": "expired", "page": "7",
    })
    assert response.status_code == 303
    parsed = urlsplit(response.headers["location"])
    params = parse_qs(parsed.query)
    assert params["q"] == [query] and params["access"] == ["expired"] and params["page"] == ["7"]
    assert "done" in params and parsed.fragment.startswith("period-")


async def test_student_card_barbell_stage_states(client, session_factory, clock):
    async with session_factory() as session:
        user = await _user(session, clock, 72021, "Stage QA", "stage_qa")
        checklist = Checklist(
            user_id=user.id, report_date=clock.now().date(), mode="evening_today", timezone="UTC",
            scheduled_for=clock.now(), deadline_at=clock.now() + timedelta(days=1), program_day_index=29,
            program_week=5, week_day=1, chat_id=user.telegram_id,
        )
        session.add(checklist)
        user_id = user.id
        await session.commit()

    await login(client)
    middle = (await client.get(f"/users/{user_id}")).text
    assert 'class="students-stage done"' in middle
    assert 'class="students-stage current" open' in middle
    assert middle.count('class="students-stage future"') == 3
    assert 'class="students-plate done"' in middle
    assert 'class="students-plate current"' in middle
    assert 'class="students-plate future"' in middle

    async with session_factory() as session:
        checklist = await session.scalar(select(Checklist).where(Checklist.user_id == user_id))
        checklist.program_week = 19
        checklist.program_day_index = 127
        await session.commit()
    finished = (await client.get(f"/users/{user_id}")).text
    assert "Этапы завершены" in finished
    assert finished.count('class="students-stage done"') == 5
    assert 'students-stage current' not in finished and 'students-stage future' not in finished
