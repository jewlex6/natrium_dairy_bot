"""Страница «Материалы»: полки, очередь пустых, поиск, порядок, старые адреса, права и живой экран ученика."""

import json
import re

import httpx
import pytest
from sqlalchemy import func, select

from natrium.models import Assignment, ContentItem, ContentProgress, Level, TelegramUser
from natrium.services import materials
from natrium.services.admins import create_admin
from tests.test_admin_catalog import get_level
from tests.test_admin_content import BASE, by_title, new_form
from tests.test_admin_level_removal import app, client  # noqa: F401
from tests.test_admin_web import PASSWORD, login
from tests.test_progression import setup

LEVEL = "nutrition.vegetables"


async def board_of(session_factory):
    async with session_factory() as s:
        return await materials.load_board(s)


async def state_of(session_factory):
    """Всё, что предпросмотр мог бы оставить после себя."""
    async with session_factory() as s:
        rows = (await s.execute(select(ContentItem.id, ContentItem.title, ContentItem.level_id, ContentItem.topic,
                                       ContentItem.position, ContentItem.updated_at).order_by(ContentItem.id))).all()
        counts = [await s.scalar(select(func.count()).select_from(model))
                  for model in (TelegramUser, Assignment, ContentProgress)]
    return rows, counts


async def preview(client, csrf, shelf, *, active="", drafts=()):  # noqa: F811
    return await client.post("/catalog/content/preview", data={
        "csrf_token": csrf, "shelf": shelf, "active": str(active), "drafts": json.dumps(list(drafts))})


def draft(item: ContentItem, shelf: str, **over):
    return {"id": item.id, "shelf": shelf, "target": shelf, "title": item.title, "body": item.body or "",
            "url": item.url or "", "status": item.status, "role": item.role, "source_type": item.source_type, **over}


async def test_every_shelf_opens_and_builds_phone(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    board = await board_of(session_factory)
    shelves = board.program_shelves()
    assert [t.code for t in board.topics] == ["nutrition", "sleep", "activity", "habits"]
    assert shelves[0].id == "nutrition" and sum(s.level is not None for s in shelves) > 20
    for shelf in shelves:
        page = await client.get(f"/catalog/content?shelf={shelf.id}")
        assert page.status_code == 200, shelf.id
        items = board.of(shelf.id)
        assert all(f'data-material="{item.id}"' in page.text for item in items), shelf.id
        response = await preview(client, csrf, shelf.id, active=items[0].id if items else "")
        assert response.status_code == 200, f"{shelf.id}: {response.text}"
        screens = response.json()["screens"]
        assert screens["library"]["title"] != "Экран недоступен", shelf.id
        if shelf.level is not None:
            assert screens["task"]["hero"]["level"] == shelf.level.position and response.json()["chat"], shelf.id
        else:
            assert not response.json()["chat"]
    assert "Общая полка" in (await client.get("/catalog/content")).text


async def test_counts_todo_queue_and_filling(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    board = await board_of(session_factory)
    queue = board.todo()
    assert queue and all(materials.is_empty(item) for _, item in queue)
    page = (await client.get("/catalog/content?shelf=todo")).text
    assert f"<span>Нужно заполнить</span><b>{len(queue)}</b>" in page
    assert page.count('class="mt-item"') == len(queue)
    shelf, item = queue[0]
    filled = await client.post(f"{BASE}/{shelf.id}/{item.id}", data={
        **draft(item, shelf.id, url="https://youtu.be/abc", status="ready"), "csrf_token": csrf, "view": "todo",
        "updated_at": item.updated_at.isoformat()})
    assert filled.status_code == 200, filled.text
    body = filled.json()
    assert body["view"] == "todo" and f'data-material="{item.id}"' not in body["html"]
    assert f"<span>Нужно заполнить</span><b>{len(queue) - 1}</b>" in body["rail"]
    assert (await board_of(session_factory)).empty_count(shelf.id) == board.empty_count(shelf.id) - 1


async def test_order_in_general_shelf_and_within_level_group(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    board = await board_of(session_factory)
    shelf = next(code for code in ("nutrition", "sleep", "activity", "habits") if len(board.of(code)) > 1)
    other = "sleep" if shelf != "sleep" else "habits"
    first, second = board.of(shelf)[:2]
    form = {"csrf_token": csrf, "direction_step": "up", "updated_at": second.updated_at.isoformat()}
    moved = await client.post(f"{BASE}/{shelf}/{second.id}/move", data=form)
    assert moved.status_code == 200 and second.id in moved.json()["touched"]
    assert [i.id for i in (await board_of(session_factory)).of(shelf)][:2] == [second.id, first.id]
    assert (await client.post(f"{BASE}/{shelf}/{second.id}/move", data=form)).status_code == 409
    assert (await client.post(f"{BASE}/{other}/{second.id}/move", data=form)).status_code == 404

    # у уровня сосед — только из той же группы: первое «Почитать» не поднимается выше «Посмотреть»
    level = await get_level(world, LEVEL)
    base = f"{BASE}/level-{level.id}"
    for title, kind in (("Ролик", "video"), ("Памятка", "guide")):
        form = await new_form(client, csrf, f"level-{level.id}", title=title, source_type=kind)
        assert (await client.post(base, data=form)).status_code == 200
    rows = (await board_of(session_factory)).of(f"level-{level.id}")
    reading = next(item for item in rows if not materials.is_watch(item))
    stuck = await client.post(f"{base}/{reading.id}/move", data={
        "csrf_token": csrf, "direction_step": "up", "updated_at": reading.updated_at.isoformat()})
    assert stuck.status_code == 200 and not stuck.json()["changed"]


async def test_search_across_shelves(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, LEVEL)
    shelf = f"level-{level.id}"
    form = await new_form(client, csrf, shelf, title="Зелёный ёжик", url="https://example.com/unique-42")
    item_id = (await client.post(f"{BASE}/{shelf}", data=form)).json()["id"]
    for query in ("зеленый ЕЖИК", "unique-42"):
        page = (await client.get("/catalog/content", params={"q": query})).text
        assert f"shelf={shelf}&amp;item={item_id}#m-{item_id}" in page and "Найдено <small>1</small>" in page
    assert "Ничего не нашлось" in (await client.get("/catalog/content?q=абракадабра")).text
    opened = (await client.get(f"/catalog/content?shelf={shelf}&item={item_id}")).text
    assert re.search(rf'id="m-{item_id}"[^>]*>\s*<details open>', opened)


async def test_old_addresses_redirect(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    await login(client)
    level = await get_level(world, LEVEL)
    board = await board_of(session_factory)
    shelf = next(code for code in ("nutrition", "sleep", "activity", "habits") if board.of(code))
    on_level, general = board.of(f"level-{level.id}")[0], board.of(shelf)[0]
    cases = {
        f"/catalog/content/{on_level.id}":
            f"/catalog/content?shelf=level-{level.id}&item={on_level.id}#m-{on_level.id}",
        f"/catalog/content/{general.id}": f"/catalog/content?shelf={shelf}&item={general.id}#m-{general.id}",
        f"/catalog/content/new?level={level.id}": f"/catalog/content?shelf=level-{level.id}&add=1",
        "/catalog/content/new": "/catalog/content?shelf=nutrition&add=1",
        f"/catalog/content?level={level.id}": f"/catalog/content?shelf=level-{level.id}",
        "/catalog/content?topic=habits&status=ready&page=2": "/catalog/content?shelf=habits",
        "/catalog/content?topic=onboarding": "/catalog/content?shelf=hidden",
    }
    for old, new in cases.items():
        response = await client.get(old)
        assert (response.status_code, response.headers["location"]) == (303, new), old
    assert (await client.get("/catalog/content/999999")).status_code == 404
    assert (await client.get("/catalog/content?shelf=level-999999")).status_code == 404
    assert (await client.get("/catalog/content?shelf=bogus")).status_code == 404


async def test_hidden_shelf_only_when_needed(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    board = await board_of(session_factory)
    for item in board.of("hidden"):
        async with session_factory.begin() as s:
            await s.delete(await s.get(ContentItem, item.id))
    assert "shelf=hidden" not in (await client.get("/catalog/content")).text.split("<nav aria-label=\"Полки\">")[1]
    async with session_factory.begin() as s:
        item = ContentItem(key="hidden-one", title="Только для знакомства", topic="onboarding", role="onboarding",
                           source_type="guide", status="preparing")
        s.add(item)
        await s.flush()
        item_id = item.id
    page = (await client.get("/catalog/content?shelf=hidden")).text
    assert "Ученики не видят" in page and f'data-material="{item_id}"' in page
    response = await preview(client, csrf, "hidden", active=item_id)
    assert response.status_code == 200 and response.json()["screens"] == {}
    # правка на месте не открывает материал ученику
    async with session_factory() as s:
        item = await s.get(ContentItem, item_id)
    form = {"csrf_token": csrf, "updated_at": item.updated_at.isoformat(), "title": "Правка", "body": "",
            "url": "", "status": "preparing", "source_type": "guide", "role": "library", "shelf": "hidden"}
    assert (await client.post(f"{BASE}/hidden/{item_id}", data=form)).status_code == 200
    async with session_factory() as s:
        saved = await s.get(ContentItem, item_id)
    assert (saved.title, saved.topic, saved.role) == ("Правка", "onboarding", "onboarding")


async def test_preview_shows_draft_and_writes_nothing(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, LEVEL)
    shelf = f"level-{level.id}"
    board = await board_of(session_factory)
    item = board.of(shelf)[0]
    before = await state_of(session_factory)
    evil = "</script><b>x</b>"
    changed = draft(item, shelf, title=f"Черновик {evil}", body="Текст черновика", status="ready", role="deep")
    response = await preview(client, csrf, shelf, active=item.id, drafts=[changed])
    assert response.status_code == 200, response.text
    data = response.json()
    for name in ("task", "library"):
        assert any(card["title"].endswith(f"Черновик {evil}") for card in data["screens"][name]["cards"]), name
    chat = "\n".join(data["chat"])
    assert data["day"] == 7 and "Черновик &lt;/script&gt;&lt;b&gt;x&lt;/b&gt;" in chat and evil not in chat
    assert data["needle"] == changed["title"]

    # новый, ещё без названия, и перенос на общую полку
    new = {"id": "new", "shelf": shelf, "target": shelf, "title": "", "body": "", "url": "", "status": "preparing",
           "role": "how", "source_type": "guide"}
    response = await preview(client, csrf, shelf, active="new", drafts=[new])
    assert response.status_code == 200 and response.json()["day"] == 3
    assert materials.NEW_TITLE in response.json()["chat"][0]
    moved = draft(item, shelf, target="sleep")
    response = await preview(client, csrf, "sleep", active=item.id, drafts=[moved])
    assert response.status_code == 200, response.text
    assert any(item.title in (card["title"] or "") for card in response.json()["screens"]["library"]["cards"])

    bad = await preview(client, csrf, shelf, active=item.id, drafts=[draft(item, shelf, url="ftp://x")])
    assert bad.status_code == 422 and "url" in bad.json()["errors"]
    assert (await client.post("/catalog/content/preview", data={"csrf_token": "x"})).status_code == 403
    assert (await preview(client, csrf, "level-999999")).status_code == 404
    assert await state_of(session_factory) == before


async def test_saved_markup_stays_text(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    evil = "</script><script>alert(1)</script>"
    form = await new_form(client, csrf, title=evil, body=evil)
    response = await client.post(f"{BASE}/sleep", data=form)
    assert response.status_code == 200
    for text in (response.json()["html"], (await client.get("/catalog/content?shelf=sleep")).text,
                 (await client.get("/catalog/content?q=script")).text):
        assert "<script>alert" not in text and "&lt;script&gt;alert" in text


@pytest.mark.parametrize("role", ["support", "reader"])
async def test_rights_and_csrf(world, app, session_factory, monkeypatch, role):  # noqa: F811
    from natrium.services import admins

    monkeypatch.setitem(admins._ROLE_PERMISSIONS, "reader", frozenset({admins.Permission.CATALOG_READ}))
    async with session_factory.begin() as s:
        await create_admin(s, "other", PASSWORD, role=role)
    level = await get_level(world, LEVEL)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        token = re.search(r'name="csrf_token" value="([^"]+)"', (await c.get("/login")).text).group(1)
        await c.post("/login", data={"username": "other", "password": PASSWORD, "csrf_token": token})
        page = await c.get(f"/catalog/content?shelf=level-{level.id}")
        posts = [f"{BASE}/sleep", f"{BASE}/sleep/1", f"{BASE}/sleep/1/delete", f"{BASE}/sleep/1/move"]
        for url in posts:
            assert (await c.post(url, data={"csrf_token": "wrong"})).status_code == 403, url
        if role == "support":
            assert page.status_code == 403
            return
        token = re.search(r'data-csrf="([^"]+)"', page.text).group(1)
        for url in posts:
            assert (await c.post(url, data={"csrf_token": token})).status_code == 403, url
        assert page.status_code == 200 and 'class="mt-body"' in page.text
        for marker in ("data-material-save", "data-material-delete", "data-material-move", "+ Добавить материал"):
            assert marker not in page.text
        assert (await preview(c, token, f"level-{level.id}")).status_code == 200


async def test_retired_level_is_listed_only_with_materials(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    await login(client)
    level = await get_level(world, LEVEL)
    async with session_factory.begin() as s:
        (await s.get(Level, level.id)).is_active = False
    page = (await client.get(f"/catalog/content?shelf=level-{level.id}")).text
    assert "(вне программы)" in page and "+ Добавить материал" not in page
    board = await board_of(session_factory)
    assert all(shelf.id != f"level-{level.id}" for shelf, _ in board.todo())


async def test_deleted_title_is_gone(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    form = await new_form(client, csrf)
    item_id = (await client.post(f"{BASE}/sleep", data=form)).json()["id"]
    (item,) = await by_title(session_factory, "Мой материал")
    done = await client.post(f"{BASE}/sleep/{item_id}/delete",
                             data={"csrf_token": csrf, "updated_at": item.updated_at.isoformat()})
    assert done.status_code == 200 and not await by_title(session_factory, "Мой материал")
