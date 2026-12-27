"""Материалы: полки `/catalog/content` и операции с материалом, общие с редактором уровня (static/materials.js)."""

import json
import secrets
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from natrium.admin.common import (
    DB, MAX_ID, CatalogReader, CatalogWriter, PageNotFound, RowId, check_csrf, get_clock, page_context,
    preview_available, storable, templates,
)
from natrium.admin.routes_catalog import SOURCE_TITLE
from natrium.models import ContentItem
from natrium.models.catalog import CONTENT_SOURCES
from natrium.services import content, library, materials
from natrium.services.admins import Permission, permissions_for, record_change
from natrium.services.catalog_admin import CatalogNotFound, EditConflict, ValidationFailed
from natrium.services.materials import HIDDEN, TODO, Board, Shelf

router = APIRouter(prefix="/catalog/content")

EDITOR = "editor"  # «вид» списка внутри редактора уровня; остальные виды — полки страницы материалов
ROLE_WHEN = (("why", "в 1-й день — Зачем"), ("how", "на 3-й день — Как"), ("deep", "на 7-й день — Глубже"))


def _can_write(admin) -> bool:
    return Permission.CATALOG_WRITE in permissions_for(admin.admin.role)


# ---------------------------------------------------------------- список материалов (_materials.html)

def _row(item: ContentItem, shelf: Shelf) -> dict[str, Any]:
    empty = materials.is_empty(item)
    return {
        "id": item.id, "shelf": shelf.id, "title": item.title, "body": item.body or "", "url": item.url or "",
        "link": content.item_url(item), "status": item.status, "role": item.role, "source_type": item.source_type,
        "stamp": item.updated_at.isoformat(), "empty": empty,
        "state": "нет текста и ссылки" if empty else "готов" if item.status == "ready" else "готовится",
        "day": content.CARD_DAYS.get(item.role) if shelf.level is not None else None,
    }


def shelf_label(shelf: Shelf) -> str:
    if shelf.level is not None:
        title = f"{materials.TOPIC_TITLE[shelf.topic]} · {shelf.level.position}. {shelf.level.title}"
        return title if shelf.level.is_active else f"{title} (вне программы)"
    if shelf.topic:
        return f"{materials.TOPIC_TITLE[shelf.topic]} · общая полка"
    return "Ученики не видят" if shelf.id == HIDDEN else "Нужно заполнить"


def _where(board: Board, current: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """Куда можно перенести: общая полка темы или действующий уровень (и тот, где материал сейчас)."""
    groups = []
    for topic in board.topics:
        options = [
            (shelf.id, "Общая полка" if shelf.level is None else f"{shelf.level.position}. {shelf.level.title}")
            for shelf in topic.shelves if shelf.level is None or shelf.level.is_active or shelf.id == current
        ]
        groups.append((topic.title, options))
    return groups


def render_list(
    shelf: Shelf, items: list[ContentItem], *, can_write: bool, board: Board | None = None, add_open: bool = False,
    open_id: int | None = None,
) -> str:
    """Материалы полки с правкой. Без `board` (редактор уровня) переноса на другую полку нет."""
    if shelf.level is not None:
        groups = [(label, [_row(i, shelf) for i in items if materials.is_watch(i) is watch])
                  for label, watch in (("Посмотреть", True), ("Почитать глубже", False))]
    else:
        groups = [(None, [_row(i, shelf) for i in items])]
    return _render(
        [group for group in groups if group[1]], can_write=can_write, board=board, open_id=open_id,
        add=shelf.id if shelf.accepts_new else None, add_open=add_open or (shelf.accepts_new and not items),
        order=True, empty_text="На этой полке пока нет материалов.",
    )


def _render_todo(board: Board, *, can_write: bool, open_id: int | None = None) -> str:
    groups: dict[str, tuple[str, list]] = {}
    for shelf, item in board.todo():
        groups.setdefault(shelf.id, (shelf_label(shelf), []))[1].append(_row(item, shelf))
    return _render(
        list(groups.values()), can_write=can_write, board=board, open_id=open_id, add=None, add_open=False,
        order=False, empty_text="Всё заполнено: у каждого материала программы есть текст или ссылка.",
    )


def _render(groups: list, *, can_write: bool, board: Board | None, **context) -> str:
    rows = [row for _label, found in groups for row in found]
    return templates.get_template("_materials.html").render(
        groups=groups, can_write=can_write, sources=CONTENT_SOURCES, source_title=SOURCE_TITLE, roles=ROLE_WHEN,
        where={shelf_id: _where(board, shelf_id) for shelf_id in {row["shelf"] for row in rows} | {context["add"]}
               if shelf_id} if board else None,
        request_key=secrets.token_hex(16), **context,
    )


# ---------------------------------------------------------------- страница

def _plural(number: int, forms: tuple[str, str, str]) -> str:
    last, last2 = number % 10, number % 100
    if last == 1 and last2 != 11:
        return forms[0]
    return forms[1] if 2 <= last <= 4 and not 12 <= last2 <= 14 else forms[2]


def _empties(number: int) -> str:
    return f"{number} {_plural(number, ('пустой', 'пустых', 'пустых'))}"


def _rail(board: Board, current: str) -> str:
    topics = []
    for topic in board.topics:
        shelves = [{
            "id": shelf.id, "level": shelf.level, "total": len(board.of(shelf.id)),
            "empty": board.empty_count(shelf.id),
        } for shelf in topic.shelves]
        topics.append({
            "code": topic.code, "title": topic.title, "emoji": topic.emoji, "shelves": shelves,
            "open": any(shelf["id"] == current for shelf in shelves),
            "empty": sum(board.empty_count(s.id) for s in topic.shelves if s.level is None or s.level.is_active),
        })
    return templates.get_template("_materials_rail.html").render(
        topics=topics, current=current, todo=len(board.todo()), hidden=len(board.of(HIDDEN)), empties=_empties,
        label=shelf_label(board.shelves[current]),
    )


def _shelf_html(board: Board, shelf: Shelf, *, can_write: bool, add_open: bool = False,
                open_id: int | None = None) -> str:
    if shelf.id == TODO:
        items_html = _render_todo(board, can_write=can_write, open_id=open_id)
        count = len(board.todo())
    else:
        items = board.of(shelf.id)
        items_html = render_list(shelf, items, can_write=can_write, board=board, add_open=add_open, open_id=open_id)
        count = len(items)
    return templates.get_template("_materials_shelf.html").render(
        shelf=shelf, label=shelf_label(shelf), count=count, list_html=items_html,
        topic=materials.TOPIC_TITLE.get(shelf.topic or ""),
    )


def _default_shelf(board: Board) -> str:
    return board.topics[0].shelves[0].id if board.topics else library.TOPICS[0]


async def _page(
    request: Request, session, admin, *, shelf_id: str | None, query: str = "", add_open: bool = False,
    open_id: int | None = None,
) -> HTMLResponse:
    board = await materials.load_board(session)
    shelf_id = shelf_id or _default_shelf(board)
    shelf = board.shelves.get(shelf_id)
    if shelf is None:
        raise PageNotFound("Такой полки нет.")
    can_write = _can_write(admin)
    results = None
    if query:
        results = [
            {"shelf": found.id, "label": shelf_label(found), "item": item}
            for found, item in materials.search(board, query)
        ]
    return templates.TemplateResponse(request, "catalog_content.html", page_context(
        admin, shelf=shelf, q=query, results=results, rail_html=_rail(board, shelf.id),
        shelf_html="" if query else _shelf_html(
            board, shelf, can_write=can_write, add_open=add_open, open_id=open_id),
        label=shelf_label(shelf), can_write=can_write, preview_available=preview_available(request),
    ))


def _shelf_url(shelf_id: str, *, item: int | None = None, add: bool = False) -> str:
    query = {"shelf": shelf_id} | ({"item": item} if item else {}) | ({"add": 1} if add else {})
    return f"/catalog/content?{urlencode(query)}" + (f"#m-{item}" if item else "")


@router.get("", response_class=HTMLResponse)
async def content_page(
    request: Request, session: DB, admin: CatalogReader, shelf: str = "", q: str = "", item: str = "",
    add: bool = False, topic: str = "", level: str = "",
):
    if not shelf and (level or topic):  # адреса прежнего списка с фильтрами
        if level.isascii() and level.isdigit():
            shelf = materials.level_shelf_id(int(level))
        else:
            shelf = topic if topic in library.TOPICS else HIDDEN if topic == "onboarding" else ""
        return RedirectResponse(_shelf_url(shelf) if shelf else "/catalog/content", status_code=303)
    open_id = int(item) if item.isascii() and item.isdigit() and len(item) < 10 else None
    return await _page(
        request, session, admin, shelf_id=shelf or None, query=q.strip(), add_open=add, open_id=open_id)


@router.get("/new")
async def content_new(session: DB, admin: CatalogWriter, level: str = ""):
    if level.isascii() and level.isdigit() and len(level) < 10:
        shelf_id = materials.level_shelf_id(int(level))
    else:
        shelf_id = _default_shelf(await materials.load_board(session))
    return RedirectResponse(_shelf_url(shelf_id, add=True), status_code=303)


@router.get("/{item_id}")
async def content_item(item_id: RowId, session: DB, admin: CatalogReader):
    item = await session.get(ContentItem, item_id)
    if item is None:
        raise PageNotFound("Материал не найден.")
    return RedirectResponse(_shelf_url(materials.shelf_id_of(item), item=item.id), status_code=303)


# ---------------------------------------------------------------- изменения (JSON для materials.js)

async def _change(request: Request, shelf_id: str, session, admin, operation) -> JSONResponse:
    """Общий ход изменения: CSRF, полка, операция, запись изменения, заново нарисованный вид."""
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    values = {key: str(form[key]) for key in materials.MATERIAL_FIELDS if key in form}
    view = str(form.get("view") or shelf_id)
    try:
        shelf = await materials.get_shelf(session, shelf_id)
        target = str(form.get("shelf") or "")
        target = await materials.get_shelf(session, target) if target and target != shelf.id else None
        action, result, touched = await operation(shelf, form, values, target)
        object_id = result.obj.id
        if result.changed:
            record_change(session, actor_id=admin.admin.id, action=f"catalog.content.{action}",
                          object_key=object_id, now=get_clock(request).now())
        await session.commit()
    except ValidationFailed as exc:
        await session.rollback()
        return JSONResponse({"errors": exc.errors}, status_code=422)
    except EditConflict as exc:
        await session.rollback()
        return JSONResponse({"message": exc.message}, status_code=409)
    except CatalogNotFound:
        await session.rollback()
        return JSONResponse({"message": materials.NOT_HERE}, status_code=404)
    data = {"id": object_id, "changed": result.changed, "touched": touched}
    if view == EDITOR:
        items = await materials.shelf_items(session, shelf)
        data |= {
            "html": render_list(shelf, items, can_write=True),
            "ready": sum(item.status == "ready" for item in items),
            "preparing": sum(item.status != "ready" for item in items),
        }
    else:
        board = await materials.load_board(session)
        # После переноса открывается новая полка с этим материалом.
        view_shelf = board.shelves.get(target.id if target else view) or board.shelves[shelf.id]
        data |= {
            "view": view_shelf.id, "url": _shelf_url(view_shelf.id),
            "html": _shelf_html(board, view_shelf, can_write=True, open_id=object_id if target else None),
            "rail": _rail(board, view_shelf.id),
        }
    return JSONResponse(data)


@router.post("/shelf/{shelf_id}", response_class=JSONResponse)
async def material_create(request: Request, shelf_id: str, session: DB, admin: CatalogWriter):
    async def operation(shelf, form, values, target):
        result = await materials.create_material(
            session, target or shelf, values, str(form.get("request_key") or ""))
        return "create", result, []

    return await _change(request, shelf_id, session, admin, operation)


@router.post("/shelf/{shelf_id}/{item_id}", response_class=JSONResponse)
async def material_update(request: Request, shelf_id: str, item_id: RowId, session: DB, admin: CatalogWriter):
    async def operation(shelf, form, values, target):
        result = await materials.update_material(
            session, shelf, item_id, values, str(form.get("updated_at") or ""), target)
        return "update", result, []

    return await _change(request, shelf_id, session, admin, operation)


@router.post("/shelf/{shelf_id}/{item_id}/delete", response_class=JSONResponse)
async def material_delete(request: Request, shelf_id: str, item_id: RowId, session: DB, admin: CatalogWriter):
    async def operation(shelf, form, values, target):
        result = await materials.delete_material(session, shelf, item_id, str(form.get("updated_at") or ""))
        return "delete", result, []

    return await _change(request, shelf_id, session, admin, operation)


@router.post("/shelf/{shelf_id}/{item_id}/move", response_class=JSONResponse)
async def material_move(request: Request, shelf_id: str, item_id: RowId, session: DB, admin: CatalogWriter):
    async def operation(shelf, form, values, target):
        step = -1 if str(form.get("direction_step") or "") == "up" else 1
        result, touched = await materials.move_material(
            session, shelf, item_id, step, str(form.get("updated_at") or ""))
        return "update", result, touched

    return await _change(request, shelf_id, session, admin, operation)


# ---------------------------------------------------------------- предпросмотр

def _draft_id(raw: object) -> int:
    number = int(raw)
    if not 0 < number <= MAX_ID:
        raise ValueError
    return number


def _drafts(raw: str) -> list[materials.Draft]:
    try:
        rows = json.loads(raw or "[]")
        if not storable(rows):
            raise ValueError
        return [materials.Draft(
            None if row["id"] == "new" else _draft_id(row["id"]), str(row["shelf"]), str(row.get("target") or row["shelf"]),
            {key: str(row[key]) for key in materials.MATERIAL_FIELDS if key in row},
        ) for row in rows]
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise CatalogNotFound("Черновик не разобран.") from None


@router.post("/preview", response_class=JSONResponse)
async def content_preview(request: Request, session: DB, admin: CatalogReader):
    """Экран ученика с несохранёнными правками; в базе ничего не остаётся."""
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    active = str(form.get("active") or "")
    settings = request.app.state.settings
    await session.rollback()  # своё соединение админки не держим, пока строится образец
    try:
        result = await materials.preview(
            request.app.state.engine, shelf_id=str(form.get("shelf") or ""),
            active=int(active) if active.isascii() and active.isdigit() and len(active) < 10 else active or None,
            drafts=_drafts(str(form.get("drafts") or "")), now=get_clock(request).now(),
            copy_enabled=settings.channel_copy_enabled, channel=settings.content_channel,
        )
    except ValidationFailed as exc:
        return JSONResponse({"errors": exc.errors}, status_code=422)
    except (CatalogNotFound, EditConflict):
        return JSONResponse({"message": materials.NOT_HERE}, status_code=404)
    return JSONResponse(result)
