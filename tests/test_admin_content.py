"""Добавление, удаление и привязка материалов в админке; свёрнутые карточки."""

import re

import pytest
from sqlalchemy import func, select

from natrium.models import AdminAuditEvent, ContentItem, ContentProgress, DeletedContentItem, Level
from natrium.services.catalog import seed_catalog
from tests.test_admin_catalog import get_level
from tests.test_admin_level_removal import app, client  # noqa: F401
from tests.test_admin_web import login
from tests.test_progression import setup

STAMP = re.compile(r'name="updated_at" value="([^"]+)"')
KEY = re.compile(r'name="request_key" value="([0-9a-f]{32})"')


async def new_form(client, csrf, query="", **over):  # noqa: F811
    page = await client.get(f"/catalog/content/new{query}")
    assert page.status_code == 200
    return {"csrf_token": csrf, "request_key": KEY.search(page.text).group(1), "title": "Мой материал",
            "level_id": "", "topic": "sleep", "role": "library", "source_type": "guide", "url": "",
            "body": "Текст", "status": "ready", "position": "", **over}


async def by_title(session_factory, title):
    async with session_factory() as s:
        return list((await s.scalars(select(ContentItem).where(ContentItem.title == title))).all())


async def test_create_attach_and_detach(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, "nutrition.vegetables")
    preset = (await client.get(f"/catalog/content/new?level={level.id}")).text
    assert re.search(rf'<option value="{level.id}"[^>]* selected>', preset)

    form = await new_form(client, csrf, level_id=str(level.id), role="how")
    form.pop("topic")  # у материала уровня поле темы выключено
    created = await client.post("/catalog/content/new", data=form)
    assert created.status_code == 303
    assert (await client.get(created.headers["location"])).status_code == 200
    (item,) = await by_title(session_factory, "Мой материал")
    assert (item.level_id, item.topic, item.role) == (level.id, "nutrition", "how") and item.position > 1
    # двойная отправка не создаёт дубль, другие значения по тому же ключу — конфликт
    assert (await client.post("/catalog/content/new", data=form)).status_code == 303
    assert (await client.post("/catalog/content/new", data={**form, "title": "Другой"})).status_code == 409
    assert len(await by_title(session_factory, "Мой материал")) == 1

    url = f"/catalog/content/{item.id}"
    save = {**form, "position": str(item.position), "level_id": "", "topic": "habits",
            "updated_at": STAMP.search((await client.get(url)).text).group(1)}
    bad = await client.post(url, data=save)  # роль «Как» библиотеке не подходит
    assert bad.status_code == 422 and "для материала без уровня" in bad.text
    assert (await client.post(url, data={**save, "role": "library"})).status_code == 303
    (item,) = await by_title(session_factory, "Мой материал")
    assert (item.level_id, item.topic, item.role) == (None, "habits", "library")
    async with session_factory() as s:
        actions = list((await s.scalars(select(AdminAuditEvent.action).order_by(AdminAuditEvent.id))).all())
    assert actions == ["catalog.content.create", "catalog.content.update"]


@pytest.mark.parametrize(("over", "field"), [
    ({"topic": ""}, "Тема"), ({"topic": "onboarding"}, "Тема"), ({"role": "why"}, "Роль"),
    ({"source_type": "bogus"}, "Тип"), ({"level_id": "999999"}, "Уровень"), ({"level_id": "x"}, "Уровень"),
    ({"title": ""}, "Название"), ({"body": ""}, "добавь ссылку или текст"), ({"position": "1000"}, "Позиция"),
    ({"source_type": "telegram_post", "url": "https://example.com/1"}, "Telegram"),
    ({"request_key": "bad"}, "ключ формы обновлён"),
])
async def test_create_validation(world, client, session_factory, over, field):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    r = await client.post("/catalog/content/new", data=await new_form(client, csrf, **over))
    assert r.status_code == 422 and field in r.text
    assert not await by_title(session_factory, "Мой материал")


async def test_cannot_attach_to_removed_level(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, "nutrition.protein")
    async with session_factory() as s:
        (await s.get(Level, level.id)).is_active = False
        await s.commit()
    form = await new_form(client, csrf, level_id=str(level.id), role="how")
    assert (await client.post("/catalog/content/new", data=form)).status_code == 422


async def test_delete_confirms_and_survives_reseed(world, client, session_factory):  # noqa: F811
    uid = await setup(world, None)
    csrf = await login(client)
    async with session_factory() as s:
        item = await s.scalar(select(ContentItem).where(ContentItem.key.like("library:%")).limit(1))
        s.add(ContentProgress(user_id=uid, content_item_id=item.id, studied_at=item.created_at))
        await s.commit()
        total = await s.scalar(select(func.count()).select_from(ContentItem))
    url = f"/catalog/content/{item.id}/delete"
    form = {"csrf_token": csrf, "updated_at": item.updated_at.isoformat(), "topic": item.topic}
    assert (await client.post(url, data={**form, "csrf_token": "x"})).status_code == 403
    assert "Вернуть его будет нельзя" in (await client.post(url, data=form)).text
    stale = {**form, "confirmed": "1", "updated_at": "2020-01-01T00:00:00+00:00"}
    assert (await client.post(url, data=stale)).status_code == 409
    async with session_factory() as s:
        assert await s.get(ContentItem, item.id) is not None

    deleted = await client.post(url, data={**form, "confirmed": "1"})
    assert deleted.status_code == 303 and f"topic={item.topic}" in deleted.headers["location"]
    assert "Материал удалён" in (await client.get(deleted.headers["location"])).text
    assert (await client.post(url, data={**form, "confirmed": "1"})).status_code == 404
    async with session_factory() as s:
        await seed_catalog(s)
        await s.commit()
        assert await s.scalar(select(func.count()).select_from(ContentItem)) == total - 1
        assert await s.get(DeletedContentItem, item.key) is not None
        assert await s.scalar(select(func.count()).select_from(ContentProgress)) == 0


async def test_list_is_collapsed_with_level_in_heading(world, client, session_factory):  # noqa: F811
    await setup(world, None)
    await login(client)
    level = await get_level(world, "nutrition.vegetables")
    text = (await client.get(f"/catalog/content?level={level.id}")).text
    assert f"Питание · {level.position}. {level.title}" in text
    items = re.findall(r'<details id="content-\d+"[^>]*>', text)
    assert items and not any(" open" in tag for tag in items)
