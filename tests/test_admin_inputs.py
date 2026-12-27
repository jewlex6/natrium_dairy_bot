"""Граничные входы админки: чужие номера, огромные числа и NUL не должны давать 500.

Маршруты берутся из app.routes, поэтому новый маршрут с номером проверяется сам.
"""

import json
import re
import typing

import httpx
import pytest
from fastapi.routing import APIRoute, iter_route_contexts

from natrium.admin.app import create_app
from natrium.config import Settings
from natrium.services.admin_students import set_demo_flag
from natrium.services.admins import create_admin
from natrium.services.catalog import seed_catalog
from natrium.services.library import TOPICS
from natrium.services.users import TelegramIdentity, register_user

PASSWORD = "correct horse battery"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
BAD_IDS = (0, -1, 999_999, 32_768, 2**31, 2**63 - 1, 2**63, 10**30)
BAD_NUMBERS = (0, -1, -(10**30), 2**31, 2**63, 10**30)
NUL = "a\x00b"
PATH_DEFAULTS = {"shelf_id": TOPICS[0], "action": "next_day", "key": "x", "level_id": "1"}


def _is_int(annotation) -> bool:
    return annotation is int or any(_is_int(arg) for arg in typing.get_args(annotation))


def _params(dependant) -> list[tuple[str, str, object]]:
    """(где, имя, тип) всех параметров маршрута вместе с параметрами зависимостей."""
    found = [
        (place, field.alias, field.field_info.annotation)
        for place in ("path", "query", "body")
        for field in getattr(dependant, f"{place}_params")
    ]
    for inner in dependant.dependencies:
        found += _params(inner)
    return found


def _routes() -> list[tuple[str, str, list]]:
    app = create_app(settings=Settings(_env_file=None, database_url="postgresql+asyncpg://x@localhost/x_test",
                                       bot_token=None, demo_mode=True))
    found = []
    for context in iter_route_contexts(app.routes):
        if isinstance(context.original_route, APIRoute):
            found += [(method, context.path, _params(context.dependant)) for method in sorted(context.methods)]
    return found


ROUTES = _routes()
IDS = [f"{method} {path}" for method, path, _ in ROUTES]


@pytest.fixture
async def admin(session_factory, settings, clock):
    """Вошедший администратор при включённом демо-режиме: (клиент, CSRF, номер демо-ученика)."""
    async with session_factory() as s:
        await seed_catalog(s)  # без направлений маршруты уровней не доходят до номера
        await create_admin(s, "anton", PASSWORD)
        user, _ = await register_user(
            s, TelegramIdentity(1001, first_name="Аня"), now=clock.now(), default_timezone="UTC")
        await set_demo_flag(s, user.id, True)
        await s.commit()
        uid = user.id
    app = create_app(settings=settings.model_copy(update={"demo_mode": True}), session_factory=session_factory,
                     clock=clock)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        token = CSRF_RE.search((await client.get("/login")).text).group(1)
        await client.post("/login", data={"username": "anton", "password": PASSWORD, "csrf_token": token})
        csrf = CSRF_RE.search((await client.get("/users")).text).group(1)
        yield client, csrf, uid


async def call(client, csrf, method, path, params, *, path_values=(), query=None, form=None):
    """Запрос по шаблону маршрута: остальные параметры — допустимые, чтобы дойти до проверяемого."""
    values = dict(path_values)
    for name in re.findall(r"{(\w+)}", path):
        values.setdefault(name, PATH_DEFAULTS.get(name, 1))
    url = path.format(**values)
    query = {"direction": "sleep", **(query or {})}
    if method == "GET":
        return await client.get(url, params=query)
    data = {"csrf_token": csrf, "direction": "sleep", **(form or {})}
    return await client.post(url, params=query, data=data)


def test_every_router_is_walked():
    paths = {path for _method, path, _params_ in ROUTES}
    assert {"/users/{user_id}", "/users/{user_id}/demo/points", "/catalog/content/{item_id}",
            "/catalog/levels/{level_id}", "/surveys"} <= paths


@pytest.mark.parametrize("method,path,params", ROUTES, ids=IDS)
async def test_bad_path_numbers_are_not_found(admin, method, path, params):
    client, csrf, uid = admin
    for name in [name for place, name, kind in params if place == "path" and _is_int(kind)]:
        for value in (*BAD_IDS, "abc"):
            response = await call(client, csrf, method, path, params, path_values={name: value})
            assert response.status_code == 404, (name, value, response.status_code)
            assert "text/html" in response.headers["content-type"] or "message" in response.json(), (name, value)


@pytest.mark.parametrize("method,path,params", ROUTES, ids=IDS)
async def test_bad_query_and_form_numbers_do_not_crash(admin, method, path, params):
    client, csrf, uid = admin
    own = {"user_id": uid} if "{user_id}" in path else {}
    for place, name, kind in params:
        if place == "path" or not _is_int(kind):
            continue
        for value in BAD_NUMBERS:
            sent = {"query": {name: value}} if place == "query" else {"form": {name: str(value)}}
            response = await call(client, csrf, method, path, params, path_values=own, **sent)
            assert response.status_code < 500, (name, value)


@pytest.mark.parametrize("method,path,params", ROUTES, ids=IDS)
async def test_nul_does_not_crash(admin, method, path, params):
    client, csrf, uid = admin
    own = {"user_id": uid} if "{user_id}" in path else {}
    for place, name, _kind in params:
        if place == "path":
            response = await call(client, csrf, method, path, params, path_values={**own, name: "a%00b"})
        elif place == "query":
            response = await call(client, csrf, method, path, params, path_values=own, query={name: NUL})
        else:
            response = await call(client, csrf, method, path, params, path_values=own, form={name: NUL})
        assert response.status_code < 500, (place, name)
    if method == "POST":  # формы, которые обработчик читает сам
        response = await call(client, csrf, method, path, params, path_values=own, form={"title": NUL})
        assert response.status_code < 500


async def test_nul_in_login_search_and_hand_read_forms(admin):
    client, csrf, uid = admin
    assert (await client.get("/users", params={"q": NUL})).status_code == 422
    for url, field in (("/catalog/levels/new", "title"), (f"/catalog/content/shelf/{TOPICS[0]}", "title"),
                       ("/catalog/texts?section=home", "body:app.home.week_stage")):
        response = await client.post(url, data={"csrf_token": csrf, "direction": "sleep", field: NUL})
        assert response.status_code == 422, url
    client.cookies.clear()
    token = CSRF_RE.search((await client.get("/login")).text).group(1)
    response = await client.post("/login", data={"username": NUL, "password": PASSWORD, "csrf_token": token})
    assert response.status_code == 422


@pytest.mark.parametrize("name", ["who", "form"])
async def test_huge_person_number_in_list_address(admin, name):
    client, _csrf, _uid = admin
    response = await client.get("/users", params={name: 10**30, "done": "student"})
    assert response.status_code == 422 and "Неверный параметр" in response.text


@pytest.mark.parametrize("stage", [32_768, 10**30])
async def test_huge_survey_stage(admin, stage):
    client, _csrf, _uid = admin
    assert (await client.get("/surveys", params={"stage": stage})).status_code == 422


@pytest.mark.parametrize("text", ["a\x00b", "a\ud800b"])
async def test_survey_json_with_unstorable_text(admin, text):
    client, csrf, _uid = admin
    page = (await client.get("/surveys/questions")).text
    stamp = re.search(r'name="updated_at" value="([^"]+)"', page).group(1)
    state = json.dumps({"enabled": False, "show_in_app": False, "questions": [
        {"id": None, "text": text, "options": [{"id": None, "label": "да"}, {"id": None, "label": "нет"}]}]})
    for url in ("/surveys/questions", "/surveys/questions/preview"):
        response = await client.post(url, data={"csrf_token": csrf, "updated_at": stamp, "state": state})
        assert response.status_code == 422, url


@pytest.mark.parametrize("drafts", [
    f'[{{"id": {10**30}, "shelf": "{TOPICS[0]}"}}]', f'[{{"id": 1e999, "shelf": "{TOPICS[0]}"}}]',
    f'[{{"id": "new", "shelf": "{TOPICS[0]}", "title": "a\\u0000b"}}]', "[" * 100_000,
])
async def test_material_preview_with_broken_drafts(admin, drafts):
    client, csrf, _uid = admin
    response = await client.post("/catalog/content/preview",
                                 data={"csrf_token": csrf, "shelf": TOPICS[0], "drafts": drafts})
    assert response.status_code == 404
