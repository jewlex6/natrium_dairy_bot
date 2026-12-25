"""Добавление, удаление и перенос материалов в админке. Полки, поиск и предпросмотр — test_admin_materials."""

import re

import pytest
from sqlalchemy import func, select

from natrium.models import AdminAuditEvent, ContentItem, ContentProgress, DeletedContentItem, Level
from natrium.services.catalog import seed_catalog
from tests.test_admin_catalog import get_level
from tests.test_admin_level_removal import app, client  # noqa: F401
from tests.test_admin_web import login
from tests.test_progression import setup

KEY = re.compile(r'data-request-key="([0-9a-f]{32})"')
BASE = "/catalog/content/shelf"


async def new_form(client, csrf, shelf="sleep", **over):  # noqa: F811
    page = await client.get(f"/catalog/content?shelf={shelf}")
    assert page.status_code == 200
    return {"csrf_token": csrf, "request_key": KEY.search(page.text).group(1), "title": "Мой материал",
            "role": "how", "source_type": "guide", "url": "", "body": "Текст", "status": "ready", **over}


async def by_title(session_factory, title):
    async with session_factory() as s:
        return list((await s.scalars(select(ContentItem).where(ContentItem.title == title))).all())


async def test_create_repeat_and_move_between_shelves(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, "nutrition.vegetables")
    shelf = f"level-{level.id}"
    form = await new_form(client, csrf, shelf)
    created = await client.post(f"{BASE}/{shelf}", data=form)
    assert created.status_code == 200, created.text
    (item,) = await by_title(session_factory, "Мой материал")
    assert (item.level_id, item.topic, item.role) == (level.id, "nutrition", "how") and item.position > 1
    # двойная отправка не создаёт дубль, другие значения по тому же ключу — конфликт
    assert (await client.post(f"{BASE}/{shelf}", data=form)).status_code == 200
    assert (await client.post(f"{BASE}/{shelf}", data={**form, "title": "Другой"})).status_code == 409
    assert len(await by_title(session_factory, "Мой материал")) == 1

    # на общую полку: роль приводится к библиотечной, материал встаёт в конец
    edit = {**form, "shelf": "habits", "view": shelf, "updated_at": item.updated_at.isoformat()}
    moved = await client.post(f"{BASE}/{shelf}/{item.id}", data=edit)
    assert moved.status_code == 200, moved.text
    assert moved.json()["view"] == "habits" and f'data-material="{item.id}"' in moved.json()["html"]
    (item,) = await by_title(session_factory, "Мой материал")
    assert (item.level_id, item.topic, item.role) == (None, "habits", "library")
    async with session_factory() as s:
        positions = list(await s.scalars(select(ContentItem.position).where(
            ContentItem.topic == "habits", ContentItem.level_id.is_(None), ContentItem.id != item.id)))
    assert item.position == max(positions, default=0) + 1
    # и обратно на уровень: роль — выбранная «Когда придёт в чат»
    back = {**form, "shelf": shelf, "role": "deep", "view": "habits", "updated_at": item.updated_at.isoformat()}
    assert (await client.post(f"{BASE}/habits/{item.id}", data=back)).status_code == 200
    (item,) = await by_title(session_factory, "Мой материал")
    assert (item.level_id, item.topic, item.role) == (level.id, "nutrition", "deep")
    async with session_factory() as s:
        actions = list((await s.scalars(select(AdminAuditEvent.action).order_by(AdminAuditEvent.id))).all())
    assert actions == ["catalog.content.create", "catalog.content.update", "catalog.content.update"]


@pytest.mark.parametrize(("over", "field"), [
    ({"title": ""}, "title"), ({"body": ""}, "status"), ({"source_type": "bogus"}, "source_type"),
    ({"status": "bogus"}, "status"), ({"source_type": "telegram_post", "url": "https://example.com/1"}, "url"),
    ({"url": "javascript:alert(1)"}, "url"), ({"request_key": "bad"}, "request_key"),
])
async def test_create_validation(world, client, session_factory, over, field):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    r = await client.post(f"{BASE}/sleep", data=await new_form(client, csrf, **over))
    assert r.status_code == 422 and field in r.json()["errors"]
    assert not await by_title(session_factory, "Мой материал")


async def test_bad_role_and_unknown_shelf(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, "nutrition.vegetables")
    shelf = f"level-{level.id}"
    r = await client.post(f"{BASE}/{shelf}", data=await new_form(client, csrf, shelf, role="library"))
    assert r.status_code == 422 and "role" in r.json()["errors"]
    form = await new_form(client, csrf)
    for bad in ("level-999999", "level-x", "onboarding", "todo", "hidden"):
        assert (await client.post(f"{BASE}/{bad}", data=form)).status_code == 404, bad
    assert not await by_title(session_factory, "Мой материал")


async def test_cannot_put_on_removed_level(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, "nutrition.protein")
    async with session_factory() as s:
        (await s.get(Level, level.id)).is_active = False
        await s.commit()
    form = await new_form(client, csrf)
    r = await client.post(f"{BASE}/level-{level.id}", data=form)
    assert r.status_code == 422 and "level_id" in r.json()["errors"]
    assert (await client.post(f"{BASE}/sleep", data=form)).status_code == 200
    (item,) = await by_title(session_factory, "Мой материал")
    edit = {**form, "shelf": f"level-{level.id}", "updated_at": item.updated_at.isoformat()}
    r = await client.post(f"{BASE}/sleep/{item.id}", data=edit)
    assert r.status_code == 422 and "level_id" in r.json()["errors"]


async def test_delete_and_survive_reseed(world, client, session_factory):  # noqa: F811
    uid = await setup(world, None)
    csrf = await login(client)
    async with session_factory() as s:
        item = await s.scalar(select(ContentItem).where(ContentItem.key.like("library:%")).limit(1))
        s.add(ContentProgress(user_id=uid, content_item_id=item.id, studied_at=item.created_at))
        await s.commit()
        total = await s.scalar(select(func.count()).select_from(ContentItem))
    url = f"{BASE}/{item.topic}/{item.id}/delete"
    form = {"csrf_token": csrf, "updated_at": item.updated_at.isoformat()}
    assert (await client.post(url, data={**form, "csrf_token": "x"})).status_code == 403
    stale = {**form, "updated_at": "2020-01-01T00:00:00+00:00"}
    assert (await client.post(url, data=stale)).status_code == 409
    async with session_factory() as s:
        assert await s.get(ContentItem, item.id) is not None

    deleted = await client.post(url, data=form)
    assert deleted.status_code == 200 and f'data-material="{item.id}"' not in deleted.json()["html"]
    assert (await client.post(url, data=form)).status_code == 404
    async with session_factory() as s:
        await seed_catalog(s)
        await s.commit()
        assert await s.scalar(select(func.count()).select_from(ContentItem)) == total - 1
        assert await s.get(DeletedContentItem, item.key) is not None
        assert await s.scalar(select(func.count()).select_from(ContentProgress)) == 0


async def test_shelf_rows_are_collapsed(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    await login(client)
    level = await get_level(world, "nutrition.vegetables")
    text = (await client.get(f"/catalog/content?shelf=level-{level.id}")).text
    assert f"Питание · {level.position}. {level.title}" in text
    assert 'data-material="' in text and not re.search(r'<details[^>]* open', text.split('class="mt-view"')[1])
