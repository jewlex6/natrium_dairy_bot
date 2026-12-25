"""Редактор уровня: предпросмотр Mini App без записи в базу, заголовки кадра и материалы уровня."""

import json
import re

import httpx
import pytest
from sqlalchemy import func, select

from natrium.admin.app import create_app
from natrium.models import AdminAuditEvent, Assignment, ContentItem, Level
from natrium.services.admins import create_admin
from natrium.services.habit_actions import Screen
from tests.test_admin_catalog import form, get_level, miniapp_task
from tests.test_admin_web import PASSWORD, app, client, level_form_data, login  # noqa: F401
from tests.test_level_variants import alternative
from tests.test_progression import setup

DATA_RE = re.compile(r'<script type="application/json" id="level-editor-data">(.*?)</script>', re.S)
KEY_RE = re.compile(r'data-request-key="([0-9a-f]{32})"')
LEVEL = "nutrition.vegetables"


async def preview(client, level: Level, csrf: str, state: str = "main", **over):
    data = {**form(level, **over), "csrf_token": csrf, "direction": level.direction_code, "state": state}
    return await client.post(f"/catalog/levels/{level.id}/preview", data=data)


async def catalog_state(session_factory):
    async with session_factory() as s:
        result = []
        for model in (Level, ContentItem, Assignment):
            result.append((await s.execute(select(model.id, model.updated_at).order_by(model.id))).all())
        result.append(await s.scalar(select(func.count()).select_from(AdminAuditEvent)))
        return result


async def items_of(session_factory, level_id: int) -> list[ContentItem]:
    async with session_factory() as s:
        return list(await s.scalars(select(ContentItem).where(ContentItem.level_id == level_id)
                                    .order_by(ContentItem.position, ContentItem.id)))


def card(screen: dict, kind: str) -> dict:
    return next(c["view"] for c in screen["cards"] if c.get("view", {}).get("type") == kind)


# --- предпросмотр ---------------------------------------------------------------------------------------------

async def test_preview_shows_unsent_edits_and_writes_nothing(world, client, session_factory):
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, LEVEL)
    before = await catalog_state(session_factory)

    response = await preview(client, level, csrf, title="Новое имя", task_text="Новое описание",
                             checklist_template="Новая строка", target_per_week="3", difficulty="5")
    assert response.status_code == 200, response.text
    body = response.json()
    screens = body["screens"]
    for screen in screens.values():
        Screen.model_validate(screen)  # контракт Mini App
    assert screens["task"]["hero"]["title"] == "Новое имя" and screens["task"]["hero"]["difficulty"] == 5
    assert card(screens["task"], "task_what")["text"] == "Новое описание"
    task = card(screens["tasks"], "task")
    assert (task["title"], task["week_total"], task["goal"]) == ("Новое имя", 3, "3 в неделю")
    current = [row for row in card(screens["path"], "ladder")["levels"] if row["state"] == "current"]
    assert [row["title"] for row in current] == ["Новое имя"]
    assert "Новая строка" in body["line"] and "0 из 3 на неделе" in body["line"]
    assert body["states"] == ["main", "plan_b"]

    assert await catalog_state(session_factory) == before
    assert (await get_level(world, LEVEL)).title == level.title


async def test_preview_matches_student_screen_for_saved_level(world, client, session_factory):
    uid = await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, LEVEL)
    body = (await preview(client, level, csrf)).json()
    async with session_factory() as s:
        student = json.loads(await miniapp_task(s, uid, "nutrition", world.clock.now()))
    shown = body["screens"]["task"]
    assert [c["title"] for c in shown["cards"]] == [c["title"] for c in student["cards"]]
    assert shown["hero"]["title"] == student["hero"]["title"]


async def test_preview_plan_b_and_alternative_states(world, client):
    csrf = await login(client)
    level = await get_level(world, "nutrition.drinks")
    over = alternative(alt_title="Другой путь", alt_checklist_template="Строка альтернативы")

    plan_b = (await preview(client, level, csrf, "plan_b", **over)).json()
    assert plan_b["state"] == "plan_b" and "🛟 План Б" in card(plan_b["screens"]["task"], "task_what")["chips"]
    assert plan_b["states"] == ["main", "plan_b", "alternative"]

    other = (await preview(client, level, csrf, "alternative", **over)).json()
    assert other["screens"]["task"]["hero"]["title"] == "Другой путь" and "Строка альтернативы" in other["line"]

    off = (await preview(client, level, csrf, "alternative", alt_enabled="0")).json()
    assert off["state"] == "main" and off["states"] == ["main", "plan_b"]


async def test_preview_of_new_level_is_last_on_path_and_not_saved(world, client, session_factory):
    csrf = await login(client)
    before = await catalog_state(session_factory)
    data = {
        "csrf_token": csrf, "direction": "sleep", "title": "Ещё не создан", "task_text": "Задание",
        "checklist_template": "Строка", "why_text": "Зачем", "plan_b_text": "План Б", "target_per_week": "4",
        "difficulty": "2", "cadence": "daily", "report_scope": "day",
    }
    response = await client.post("/catalog/levels/new/preview", data=data)
    assert response.status_code == 200, response.text
    ladder = card(response.json()["screens"]["path"], "ladder")["levels"]
    assert (ladder[-1]["title"], ladder[-1]["state"]) == ("Ещё не создан", "current")
    assert {row["state"] for row in ladder[:-1]} == {"done"}
    assert await catalog_state(session_factory) == before


async def test_preview_reports_errors_by_field(world, client, session_factory):
    csrf = await login(client)
    level = await get_level(world, LEVEL)
    before = await catalog_state(session_factory)
    response = await preview(client, level, csrf, title="", target_per_week="9")
    assert response.status_code == 422
    assert set(response.json()["errors"]) >= {"title", "target_per_week"}
    assert await catalog_state(session_factory) == before


@pytest.mark.parametrize("role", ["support", "catalog_editor"])
async def test_preview_and_materials_require_permission_and_csrf(world, app, session_factory, role):
    async with session_factory.begin() as s:
        await create_admin(s, "other", PASSWORD, role=role)
    level = await get_level(world, LEVEL)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        page = await c.get("/login")
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        await c.post("/login", data={"username": "other", "password": PASSWORD, "csrf_token": token})
        urls = (f"/catalog/levels/{level.id}/preview", "/catalog/levels/new/preview",
                f"/catalog/content/shelf/level-{level.id}", f"/catalog/content/shelf/level-{level.id}/1/delete")
        for url in urls:
            response = await c.post(url, data={"csrf_token": "wrong", "direction": "nutrition"})
            assert response.status_code == 403, url
        if role == "support":
            # Даже с верным токеном роли без каталога закрыто.
            token = re.search(r'name="csrf_token" value="([^"]+)"', (await c.get("/users")).text).group(1)
            for url in urls:
                assert (await c.post(url, data={"csrf_token": token, "direction": "nutrition"})).status_code == 403


async def test_reader_without_write_permission_sees_editor_without_buttons(world, app, session_factory, monkeypatch):
    from natrium.services import admins

    monkeypatch.setitem(admins._ROLE_PERMISSIONS, "reader", frozenset({admins.Permission.CATALOG_READ}))
    async with session_factory.begin() as s:
        await create_admin(s, "reader", PASSWORD, role="reader")
    level = await get_level(world, LEVEL)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        page = await c.get("/login")
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        await c.post("/login", data={"username": "reader", "password": PASSWORD, "csrf_token": token})
        page = await c.get(f"/catalog/levels/{level.id}?direction=nutrition")
    assert page.status_code == 200
    assert 'class="le-sections" disabled' in page.text
    for marker in ("data-save-bar", "data-material-save", "data-material-delete", "+ Добавить уровень"):
        assert marker not in page.text
    # Предпросмотр сохранённого уровня вложен в страницу: читателю POST не нужен.
    assert json.loads(DATA_RE.search(page.text).group(1))["previews"]["main"]["screens"]["task"]


# --- сборка предпросмотра и заголовки кадра -------------------------------------------------------------------

def build_app(settings, session_factory, clock, dist):
    return create_app(settings=settings, session_factory=session_factory, clock=clock, miniapp_dist=dist)


async def test_frame_headers_allow_only_preview_build(world, settings, session_factory, clock, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "preview.js").write_text("//")
    (tmp_path / "preview.html").write_text("<!doctype html><title>p</title>")
    app = build_app(settings, session_factory, clock, tmp_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        for path in ("/miniapp-preview/preview.html", "/miniapp-preview/assets/preview.js"):
            response = await c.get(path)
            assert response.status_code == 200, path
            assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
            csp = response.headers["Content-Security-Policy"]
            assert "frame-ancestors 'self'" in csp and "unsafe-inline" not in csp
        for path in ("/login", "/static/editor.js", "/healthz"):
            response = await c.get(path)
            assert response.headers["X-Frame-Options"] == "DENY", path
            assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
        assert (await c.get("/miniapp-preview/index.html")).status_code == 404


async def test_editor_works_without_preview_build(world, settings, session_factory, clock, tmp_path):
    async with session_factory.begin() as s:
        await create_admin(s, "anton", PASSWORD)
    app = build_app(settings, session_factory, clock, tmp_path / "missing")
    level = await get_level(world, LEVEL)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        csrf = await login(c)
        page = await c.get(f"/catalog/levels/{level.id}?direction=nutrition")
        assert page.status_code == 200 and "Экран телефона недоступен" in page.text and "<iframe" not in page.text
        assert (await c.get("/miniapp-preview/preview.html")).status_code == 404
        data = await level_form_data(c, level, csrf, title="Сохранено без сборки")
        assert (await c.post(f"/catalog/levels/{level.id}", data=data)).status_code == 303
    assert (await get_level(world, LEVEL)).title == "Сохранено без сборки"


async def test_team_note_is_kept_and_marked_as_hidden_from_students(world, client, session_factory):
    async with session_factory.begin() as s:
        row = await s.scalar(select(Level).where(Level.key == LEVEL))
        row.materials_text = "нужна карточка про белок"
    await login(client)
    level = await get_level(world, LEVEL)
    page = (await client.get(f"/catalog/levels/{level.id}?direction=nutrition")).text
    assert "Заметка для команды" in page and "нужна карточка про белок" in page and "Ученики её не видят" in page
    assert "для новых назначений" not in page


# --- материалы ------------------------------------------------------------------------------------------------

async def material_form(client, level: Level, csrf: str, **over) -> dict[str, str]:
    page = await client.get(f"/catalog/levels/{level.id}?direction={level.direction_code}")
    return {"csrf_token": csrf, "view": "editor", "request_key": KEY_RE.search(page.text).group(1),
            "title": "Карточка теста",
            "source_type": "guide", "role": "how", "status": "ready", "url": "", "body": "Текст карточки", **over}


async def test_material_create_update_delete_and_validation(world, client, session_factory):
    csrf = await login(client)
    level = await get_level(world, LEVEL)
    base = f"/catalog/content/shelf/level-{level.id}"
    before = len(await items_of(session_factory, level.id))

    invalid = await client.post(base, data=await material_form(client, level, csrf, title="", body=""))
    assert invalid.status_code == 422 and set(invalid.json()["errors"]) >= {"title", "status"}

    data = await material_form(client, level, csrf, level_id="999", topic="sleep")
    created = await client.post(base, data=data)
    assert created.status_code == 200, created.text
    item_id = created.json()["id"]
    assert "Карточка теста" in created.json()["html"]
    repeat = await client.post(base, data=data)  # повтор той же формы не создаёт второй материал
    assert repeat.status_code == 200 and repeat.json()["id"] == item_id
    items = await items_of(session_factory, level.id)
    assert len(items) == before + 1
    item = next(i for i in items if i.id == item_id)
    assert (item.level_id, item.topic) == (level.id, "nutrition")
    assert "Карточка теста" in (await preview(client, level, csrf)).text

    edit = {"csrf_token": csrf, "view": "editor", "title": "Переименована", "source_type": "video", "role": "deep",
            "status": "preparing", "url": "", "body": "", "updated_at": item.updated_at.isoformat()}
    updated = await client.post(f"{base}/{item_id}", data=edit)
    assert updated.status_code == 200, updated.text
    conflict = await client.post(f"{base}/{item_id}", data={**edit, "title": "Поверх чужой правки"})
    assert conflict.status_code == 409 and conflict.json()["message"]

    item = next(i for i in await items_of(session_factory, level.id) if i.id == item_id)
    assert item.title == "Переименована" and item.status == "preparing"
    stale = await client.post(f"{base}/{item_id}/delete",
                              data={"csrf_token": csrf, "view": "editor", "updated_at": edit["updated_at"]})
    assert stale.status_code == 409
    deleted = await client.post(f"{base}/{item_id}/delete",
                                data={"csrf_token": csrf, "view": "editor", "updated_at": item.updated_at.isoformat()})
    assert deleted.status_code == 200
    assert len(await items_of(session_factory, level.id)) == before
    async with session_factory() as s:
        actions = list(await s.scalars(select(AdminAuditEvent.action).order_by(AdminAuditEvent.id)))
    assert actions == ["catalog.content.create", "catalog.content.update", "catalog.content.delete"]


async def test_material_move_swaps_neighbours_of_one_group(world, client, session_factory):
    csrf = await login(client)
    level = await get_level(world, LEVEL)
    base = f"/catalog/content/shelf/level-{level.id}"
    for title in ("Первая", "Вторая"):
        assert (await client.post(base, data=await material_form(client, level, csrf, title=title))).status_code == 200

    def reading(items):
        return [i.title for i in items if i.source_type not in ("video", "podcast")]

    items = await items_of(session_factory, level.id)
    order = reading(items)
    second = next(i for i in items if i.title == "Вторая")
    data = {"csrf_token": csrf, "view": "editor", "direction_step": "up", "updated_at": second.updated_at.isoformat()}
    moved = await client.post(f"{base}/{second.id}/move", data=data)
    assert moved.status_code == 200, moved.text
    assert reading(await items_of(session_factory, level.id)) == order[:-2] + ["Вторая", "Первая"]
    assert second.id in moved.json()["touched"]
    assert (await client.post(f"{base}/{second.id}/move", data=data)).status_code == 409


async def test_material_of_another_level_is_not_editable(world, client, session_factory):
    csrf = await login(client)
    level = await get_level(world, LEVEL)
    other = await get_level(world, "nutrition.drinks")
    created = await client.post(f"/catalog/content/shelf/level-{other.id}",
                                data=await material_form(client, other, csrf))
    item_id = created.json()["id"]
    item = next(i for i in await items_of(session_factory, other.id) if i.id == item_id)
    data = {"csrf_token": csrf, "title": "Чужой", "source_type": "guide", "role": "how", "status": "ready",
            "body": "x", "url": "", "updated_at": item.updated_at.isoformat(), "direction_step": "up"}
    for suffix in ("", "/delete", "/move"):
        response = await client.post(f"/catalog/content/shelf/level-{level.id}/{item_id}{suffix}", data=data)
        assert response.status_code == 404, suffix
    assert (await items_of(session_factory, other.id))[-1].title == "Карточка теста"
