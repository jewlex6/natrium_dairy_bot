"""Редактор уровня: живой предпросмотр Mini App. Материалы уровня обслуживает routes_materials."""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from natrium.admin.common import (
    DB, PREVIEW_PAGE, CatalogWriter, LevelId, PageNotFound, check_csrf, get_clock, preview_available,
)
from natrium.admin.routes_catalog import (
    _direction,
    _level_or_404,
    _level_values,
    _submitted_level_values,
)
from natrium.admin.routes_materials import render_list
from natrium.models import Direction, Level
from natrium.models.catalog import DIRECTIONS
from natrium.services.challenges import WEEKS
from natrium.services import challenge_editor, level_editor, level_sync, materials
from natrium.services.catalog_admin import (
    ValidationFailed,
    can_edit_schedule,
    list_levels,
    new_level_prototype,
    validate_level,
)

router = APIRouter(prefix="/catalog")
preview_router = APIRouter(prefix="/miniapp-preview")


# ---------------------------------------------------------------- сборка Mini App

@preview_router.get("/" + PREVIEW_PAGE, include_in_schema=False)
async def preview_page(request: Request):
    file = request.app.state.miniapp_dist / PREVIEW_PAGE
    if not file.is_file() or file.is_symlink():
        raise PageNotFound("Сборка предпросмотра Mini App недоступна.")
    return FileResponse(file)


# ---------------------------------------------------------------- данные страницы редактора

async def editor_context(
    request: Request, session, admin, direction: Direction, level: Level, *, creating: bool, can_write: bool,
) -> dict[str, Any]:
    """Всё, что нужно редактору сверх самой формы: путь слева, материалы, охват правки и первый предпросмотр."""
    directions = []
    for code in DIRECTIONS:
        row = await session.get(Direction, code)
        rows = await list_levels(session, code)
        if row is not None:
            directions.append({"row": row, "first": rows[0].level.id if rows else None, "levels": rows})
    directions.sort(key=lambda entry: entry["row"].position)
    rail = next((entry["levels"] for entry in directions if entry["row"].code == direction.code), [])
    impact = level_sync.LevelImpact(0, 0)
    items = []
    previews: dict[str, Any] = {}
    if not creating:
        impact = await level_sync.level_impact(session, level.id)
        shelf = await materials.get_shelf(session, materials.level_shelf_id(level.id))
        items = await materials.shelf_items(session, shelf)
        now = get_clock(request).now()
        for state in level_editor.preview_states(level):
            previews[state] = await level_editor.build_preview(session, level, state, now=now)
    return {
        "directions": directions, "rail": rail, "impact": impact,
        "rail_students": await level_editor.open_students(session, [entry.level.id for entry in rail]),
        "materials_html": "" if creating else render_list(shelf, items, can_write=can_write),
        "materials_ready": sum(item.status == "ready" for item in items),
        "materials_preparing": sum(item.status != "ready" for item in items),
        "challenges": [] if creating else await _challenges(session, level.id),
        "preview_available": preview_available(request),
        "editor_data": {
            "previews": previews, "creating": creating, "saved": _level_values(level),
            "active": impact.active, "upcoming": impact.upcoming,
        },
    }


async def _challenges(session, level_id: int) -> list[tuple[int, challenge_editor.Place]]:
    """Мини-челленджи уровня для показа в редакторе; правят их на своей странице."""
    rows = await challenge_editor.load_places(session, [level_id])
    return [(week, challenge_editor.place_of(rows.get((level_id, week)))) for week in WEEKS]


# ---------------------------------------------------------------- предпросмотр

async def _preview_response(request: Request, session, level: Level, form, *, creating: bool) -> JSONResponse:
    values = _submitted_level_values(form, schedule_editable=can_edit_schedule(level), creating=creating)
    try:
        cleaned = validate_level(level, values)
    except ValidationFailed as exc:
        await session.rollback()
        return JSONResponse({"errors": exc.errors}, status_code=422)
    draft = level_editor.draft_level(level, cleaned)
    result = await level_editor.build_preview(
        session, draft, str(form.get("state") or ""), now=get_clock(request).now())
    await session.rollback()
    return JSONResponse(result)


@router.post("/levels/new/preview", response_class=JSONResponse)
async def new_level_preview(request: Request, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    direction = str(form.get("direction") or "")
    if await _direction(session, direction) is None:
        raise PageNotFound("Направление не найдено.")
    level = await new_level_prototype(session, direction)
    return await _preview_response(request, session, level, form, creating=True)


@router.post("/levels/{level_id}/preview", response_class=JSONResponse)
async def level_preview(request: Request, level_id: LevelId, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    level = await _active_level(session, level_id)
    return await _preview_response(request, session, level, form, creating=False)


# ---------------------------------------------------------------- уровень

async def _active_level(session, level_id: int) -> Level:
    level = await _level_or_404(session, level_id)
    if not level.is_active:
        raise PageNotFound("Уровень не найден.")
    return level
