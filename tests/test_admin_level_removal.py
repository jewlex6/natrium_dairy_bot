"""HTTP-контракт мягкого удаления уровней каталога."""

import asyncio
import re

import httpx
import pytest
from sqlalchemy import delete, select

from natrium.models import AdminAuditEvent, AdminUser, Assignment, ContentItem, Level
from natrium.admin.app import create_app
from natrium.services.admins import create_admin
from natrium.services.catalog import seed_catalog
from tests.test_admin_web import login
from tests.test_admin_web import level_form_data, new_level_form_data
from tests.test_admin_catalog import get_level
from tests.test_progression import setup

STAMP = re.compile(r'name="updated_at" value="([^"]+)"')
PASSWORD = "correct horse battery"


@pytest.fixture
async def app(session_factory, settings, clock):
    async with session_factory() as session:
        await create_admin(session, "anton", PASSWORD)
        await session.commit()
    return create_app(settings=settings, session_factory=session_factory, clock=clock)


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as session:
        yield session


def activity_form(level, csrf, *, confirmed=""):
    return {"csrf_token": csrf, "direction": level.direction_code, "readiness": "all",
            "updated_at": level.updated_at.isoformat(), "confirmed": confirmed}


async def test_level_chooser_defaults_to_nutrition_tabs_and_active_rows(world, client):
    await setup(world, {})
    await login(client)
    for url in ("/catalog/levels", "/catalog/levels?direction=unknown"):
        response = await client.get(url)
        assert response.status_code == 200
        assert "Питание" in response.text and "Сон" in response.text and "Активность" in response.text
        assert "Общий список" not in response.text and "Выбери направление" not in response.text
        assert 'name="removed"' not in response.text
        assert 'name="updated_at"' in response.text
        assert 'Готовность материалов' in response.text
        assert 'action="/catalog/levels/' in response.text and "/delete\"" in response.text


async def test_delete_requires_confirmation_then_soft_deletes_and_restores_with_audit(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    level = await get_level(world, "nutrition.protein")
    before = activity_form(level, csrf)

    confirm = await client.post(f"/catalog/levels/{level.id}/delete", data=before)
    assert confirm.status_code == 200 and "Удалить уровень" in confirm.text
    assert (await get_level(world, level.key)).is_active
    async with session_factory() as session:
        assert await session.scalar(select(AdminAuditEvent.id)) is None

    deleted = await client.post(f"/catalog/levels/{level.id}/delete", data={**before, "confirmed": "1"},
                                follow_redirects=False)
    assert deleted.status_code == 303
    duplicate_delete = await client.post(f"/catalog/levels/{level.id}/delete",
                                         data={**before, "confirmed": "1"}, follow_redirects=False)
    assert duplicate_delete.status_code == 303
    current = await get_level(world, level.key)
    assert not current.is_active and current.id == level.id
    async with session_factory.begin() as session:
        await seed_catalog(session)
    current = await get_level(world, level.key)
    assert (current.id, current.position, current.is_active) == (level.id, level.position, False)
    listing = await client.get("/catalog/levels?direction=nutrition")
    assert f'id="level-{level.id}"' not in listing.text
    removed = await client.get("/catalog/levels?direction=nutrition&removed=1")
    assert f'id="level-{level.id}"' in removed.text
    assert f"/catalog/levels/{level.id}/restore" in removed.text
    async with session_factory() as session:
        events = list((await session.scalars(select(AdminAuditEvent).where(
            AdminAuditEvent.action == "catalog.level.delete", AdminAuditEvent.object_key == str(level.id)))).all())
        assert len(events) == 1

    removed_stamp = STAMP.search(removed.text).group(1)
    restore_data = {**before, "updated_at": removed_stamp}
    restored = await client.post(f"/catalog/levels/{level.id}/restore", data=restore_data, follow_redirects=False)
    assert restored.status_code == 303
    duplicate_restore = await client.post(f"/catalog/levels/{level.id}/restore", data=restore_data,
                                          follow_redirects=False)
    assert duplicate_restore.status_code == 303
    assert (await get_level(world, level.key)).is_active
    async with session_factory() as session:
        actions = list((await session.scalars(select(AdminAuditEvent.action).where(
            AdminAuditEvent.object_key == str(level.id)).order_by(AdminAuditEvent.id))).all())
        assert actions == ["catalog.level.delete", "catalog.level.restore"]


async def test_last_active_basket_is_direction_wide_but_readiness_does_not_disable_other_rows(
    world, client, session_factory,
):
    await setup(world, {})
    csrf = await login(client)
    async with session_factory() as session:
        levels = list((await session.scalars(select(Level).where(
            Level.direction_code == "nutrition", Level.is_active.is_(True)).order_by(Level.position))).all())
    assert len(levels) > 2
    last = levels[0]
    async with session_factory.begin() as session:
        await session.execute(Level.__table__.update().where(
            Level.direction_code == "nutrition", Level.id != last.id).values(is_active=False))
    single = await client.get("/catalog/levels?direction=nutrition")
    assert 'id="catalog-last-level-hint"' in single.text
    assert 'disabled aria-describedby="catalog-last-level-hint"' in single.text
    assert "сначала добавьте новый или восстановите один из снятых" in single.text

    winner = levels[1]
    async with session_factory.begin() as session:
        await session.execute(Level.__table__.update().where(
            Level.direction_code == "nutrition").values(is_active=True))
        await session.execute(delete(ContentItem).where(ContentItem.level_id.in_([level.id for level in levels])))
        session.add_all([
            ContentItem(key=f"qa-preparing-{level.id}", level_id=level.id, topic="nutrition", role="deep",
                        source_type="card", title="Синтетический материал", status="preparing")
            for level in levels if level.id != winner.id
        ])
    filtered = await client.get("/catalog/levels?direction=nutrition&readiness=ready")
    ids = re.findall(r'<details id="level-(\d+)"', filtered.text)
    assert ids == [str(winner.id)]
    assert 'id="catalog-last-level-hint"' not in filtered.text
    assert 'disabled aria-describedby="catalog-last-level-hint"' not in filtered.text


async def test_delete_notice_links_to_removed_levels_for_same_direction_and_ignores_readiness(world, client):
    await setup(world, {})
    csrf = await login(client)
    level = await get_level(world, "nutrition.protein")
    data = activity_form(level, csrf, confirmed="1")
    data["readiness"] = "preparing"
    deleted = await client.post(f"/catalog/levels/{level.id}/delete", data=data, follow_redirects=False)
    assert deleted.status_code == 303
    notice_page = await client.get(deleted.headers["location"])
    assert notice_page.status_code == 200
    assert 'class="catalog-restore-notice-link" href="/catalog/levels?direction=nutrition&amp;removed=1"' in notice_page.text
    removed_page = await client.get("/catalog/levels?direction=nutrition&removed=1")
    assert f'id="level-{level.id}"' in removed_page.text


async def test_reposting_creation_key_for_deleted_manual_level_conflicts_without_reactivating(
    world, client, session_factory,
):
    await setup(world, {})
    csrf = await login(client)
    data = await new_level_form_data(client, csrf, "nutrition", request_key="a" * 32,
                                     title="Ручной уровень QA")
    created = await client.post("/catalog/levels/new", data=data, follow_redirects=False)
    assert created.status_code == 303
    match = re.search(r"created=(\d+)", created.headers["location"])
    assert match
    level_id = int(match.group(1))
    async with session_factory.begin() as session:
        level = await session.get(Level, level_id)
        level.is_active = False
    replay = await client.post("/catalog/levels/new", data=data, follow_redirects=False)
    assert replay.status_code == 409
    async with session_factory() as session:
        level = await session.get(Level, level_id)
        assert level is not None and not level.is_active


async def test_removal_rejects_stale_stamp_bad_direction_and_protected_or_last_level(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    level = await get_level(world, "nutrition.protein")
    data = activity_form(level, csrf, confirmed="1")
    assert (await client.post(f"/catalog/levels/{level.id}/delete", data={**data, "direction": "sleep"})).status_code == 404
    assert (await client.post(f"/catalog/levels/{level.id}/delete", data={**data, "direction": "bad"})).status_code == 422
    assert (await client.post(f"/catalog/levels/{level.id}/delete", data={**data, "updated_at": "stale"})).status_code == 409
    assert (await get_level(world, level.key)).is_active

    removed_key = "nutrition.shopping"
    assert await get_level(world, removed_key) is None
    protected = await get_level(world, "nutrition.vegetables")
    async with session_factory.begin() as session:
        protected = await session.get(Level, protected.id)
        protected.key = removed_key
        protected.is_active = False
    protected = await get_level(world, removed_key)
    async with session_factory.begin() as session:
        await seed_catalog(session)
    protected = await get_level(world, removed_key)
    assert protected is not None and not protected.is_active
    protected_data = activity_form(protected, csrf, confirmed="1")
    assert (await client.post(f"/catalog/levels/{protected.id}/restore", data=protected_data)).status_code == 409

    # The sole active level in a direction cannot be removed.
    active = await get_level(world, "sleep.consistent_schedule")
    async with world.session_factory.begin() as session:
        await session.execute(Level.__table__.update().where(
            Level.direction_code == "sleep", Level.id != active.id).values(is_active=False))
    active = await get_level(world, active.key)
    last_data = activity_form(active, csrf, confirmed="1")
    assert (await client.post(f"/catalog/levels/{active.id}/delete", data=last_data)).status_code == 409
    assert (await get_level(world, active.key)).is_active

    normal = await get_level(world, "nutrition.protein")
    form = await level_form_data(client, normal, csrf, title="Обычная правка")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT.+", form["updated_at"])
    assert (await client.post(f"/catalog/levels/{normal.id}", data=form)).status_code == 303
    stale = {**form, "title": "Правка по старой версии"}
    response = await client.post(f"/catalog/levels/{normal.id}", data=stale)
    assert response.status_code == 409
    assert (await get_level(world, normal.key)).title == "Обычная правка"


async def test_concurrent_deletes_cannot_remove_both_last_active_levels(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    async with session_factory() as session:
        levels = list((await session.scalars(select(Level).where(
            Level.direction_code == "sleep", Level.is_active.is_(True)).order_by(Level.position).limit(2))).all())
    async with session_factory.begin() as session:
        keep_ids = {level.id for level in levels}
        await session.execute(Level.__table__.update().where(
            Level.direction_code == "sleep", Level.id.not_in(keep_ids)).values(is_active=False))
    forms = [activity_form(level, csrf, confirmed="1") for level in levels]
    responses = await asyncio.gather(*[
        client.post(f"/catalog/levels/{level.id}/delete", data=form, follow_redirects=False)
        for level, form in zip(levels, forms)
    ])
    assert sorted(response.status_code for response in responses) == [303, 409]
    current_levels = [await get_level(world, level.key) for level in levels]
    assert sum(level.is_active for level in current_levels) == 1


async def test_delete_and_restore_require_csrf_and_catalog_write(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    level = await get_level(world, "nutrition.protein")
    data = activity_form(level, csrf, confirmed="1")
    for action in ("delete", "restore"):
        assert (await client.post(f"/catalog/levels/{level.id}/{action}",
                                  data={key: value for key, value in data.items() if key != "csrf_token"})).status_code == 403
    async with session_factory.begin() as session:
        admin = await session.scalar(select(AdminUser).where(AdminUser.username == "anton"))
        admin.role = "support"
    assert (await client.post(f"/catalog/levels/{level.id}/delete", data=data)).status_code == 403
    assert (await get_level(world, level.key)).is_active


async def test_deleted_level_cannot_be_edited_and_history_content_survive(world, client, session_factory):
    uid = await setup(world, None)
    csrf = await login(client)
    async with session_factory() as session:
        assignment = await session.scalar(select(Assignment).where(Assignment.user_id == uid))
        level = await session.get(Level, assignment.level_id)
        content_ids = list((await session.scalars(select(ContentItem.id).where(ContentItem.level_id == level.id))).all())
    data = activity_form(level, csrf, confirmed="1")
    assert (await client.post(f"/catalog/levels/{level.id}/delete", data=data)).status_code == 303
    assert (await client.get(f"/catalog/levels/{level.id}?direction={level.direction_code}")).status_code == 404
    async with session_factory() as session:
        assert await session.get(Assignment, assignment.id)
        assert list((await session.scalars(select(ContentItem.id).where(ContentItem.level_id == level.id))).all()) == content_ids
        assert (await session.get(Assignment, assignment.id)).level_snapshot == assignment.level_snapshot
