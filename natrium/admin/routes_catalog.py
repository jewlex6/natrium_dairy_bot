"""Каталог программы: уровни, материалы, мини-челленджи, шаблоны сообщений (просмотр и правка)."""

import secrets
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select

from natrium.admin.common import (
    DB, PAGE_SIZE, CatalogReader, CatalogWriter, PageNotFound, check_csrf, get_clock, page_context, templates,
)
from natrium.models import BotText, ContentItem, Direction, Level, MiniChallenge
from natrium.models.catalog import CONTENT_ROLES, CONTENT_SOURCES, CONTENT_STATUSES, CONTENT_TOPICS, DIRECTIONS
from natrium.services.admins import Permission, permissions_for, record_change
from natrium.services.catalog import RETIRED_LEVEL_KEYS
from natrium.services.catalog_admin import (
    ALTERNATIVE_FORM_FIELDS,
    CONTENT_PLACEMENT,
    DIFFICULTY_TITLES,
    LEVEL_CONTENT_ROLES,
    LEVEL_EDITABLE,
    LEVEL_SCHEDULE_FIELDS,
    LIBRARY_CONTENT_ROLES,
    LIBRARY_TOPICS,
    CatalogNotFound,
    EditConflict,
    EditResult,
    ValidationFailed,
    bot_text_placeholders,
    list_bot_texts,
    list_challenges,
    list_content,
    list_levels,
    can_edit_schedule,
    create_content,
    create_level,
    delete_content,
    count_levels_by_activity,
    set_level_active,
    list_level_students,
    list_level_materials,
    reorder_levels,
    new_level_prototype,
    update_bot_text,
    update_challenge,
    update_content,
    update_level,
)
from natrium.services.content import item_url
from natrium.services.level_variants import ALTERNATIVE_FIELDS, configured_alternative, supports_alternative
from natrium.seed.texts_data import BOT_TEXTS

router = APIRouter(prefix="/catalog")

CONTENT_FIELDS = ("title", "body", "url", "status", "position")
TOPIC_TITLE = {"nutrition": "Питание", "sleep": "Сон", "activity": "Активность", "habits": "Привычки",
               "onboarding": "Знакомство"}
ROLE_TITLE = {"why": "Зачем", "how": "Как", "deep": "Глубже", "library": "Библиотека", "onboarding": "Знакомство"}
SOURCE_TITLE = {"guide": "Руководство", "telegram_post": "Пост в Telegram", "podcast": "Подкаст",
                "card": "Карточка", "video": "Видео", "template": "Шаблон", "research": "Исследование"}
STATUS_TITLE = {"ready": "готов", "preparing": "готовится"}
READINESS_TABS = (("all", "Все"), ("ready", "Готовы"), ("preparing", "Готовятся"))
_SEED_BODIES = {t["key"]: t["body"] for t in BOT_TEXTS}


def _stamp(obj) -> str:
    return obj.updated_at.isoformat()


def _saved_notice(saved: int | None, n: int, same: int) -> str | None:
    """Уведомление после PRG-редиректа (`saved=1`); n — сколько текущих заданий получили новый текст."""
    if not saved:
        return None
    if same:
        return "Без изменений: значения совпадают с сохранёнными."
    done = f"Текст обновлён в {n} текущих заданиях" if n else "В текущих заданиях учеников менять нечего"
    return f"Сохранено. {done}; частоты применятся к новым назначениям."


def _redirect_saved(base: str, result: EditResult, **extra) -> RedirectResponse:
    query = {"saved": 1, "n": result.assignments_updated, **extra}
    if not result.changed:
        query["same"] = 1
    return RedirectResponse(f"{base}?{urlencode(query)}", status_code=303)


async def _form_page(request, admin, template, status_code, **ctx):
    return templates.TemplateResponse(request, template, page_context(admin, **ctx), status_code=status_code)


@router.get("")
async def catalog_index(admin: CatalogReader) -> RedirectResponse:
    return RedirectResponse("/catalog/levels", status_code=303)


# ---------------------------------------------------------------- уровни

@router.get("/levels", response_class=HTMLResponse)
async def levels_page(
    request: Request, session: DB, admin: CatalogReader, direction: str = "", readiness: str = "all",
    created: int | None = None, error: str | None = None, removed: bool = False,
    activity_notice: str = "",
):
    directions = list((await session.scalars(select(Direction).where(Direction.code.in_(DIRECTIONS))
                                            .order_by(Direction.position))).all())
    if not any(d.code == direction for d in directions):
        direction = directions[0].code if directions else ""
    rows = await list_levels(session, direction, readiness, removed=removed) if direction else []
    active_count, removed_count = await count_levels_by_activity(session, direction) if direction else (0, 0)
    materials_by_level = await list_level_materials(session, [row.level.id for row in rows])
    students_by_level = {}
    if Permission.STUDENTS_READ in permissions_for(admin.admin.role):
        students_by_level = await list_level_students(session, [row.level.id for row in rows])
    notice = "Уровень добавлен." if not removed and any(row.level.id == created for row in rows) else None
    if activity_notice == "deleted":
        notice = "Уровень удалён."
    elif activity_notice == "restored":
        notice = "Уровень восстановлен."
    return templates.TemplateResponse(
        request, "catalog_levels.html",
        page_context(admin, rows=rows, directions=directions, direction=direction,
                     readiness=readiness if readiness in dict(READINESS_TABS) else "all", tabs=READINESS_TABS,
                     created=created, error=error, notice=notice, students_by_level=students_by_level,
                     removed=removed, active_count=active_count, removed_count=removed_count,
                     activity_notice=activity_notice, retired_keys=RETIRED_LEVEL_KEYS,
                     difficulties=DIFFICULTY_TITLES, materials_by_level=materials_by_level,
                     role_title=ROLE_TITLE, source_title=SOURCE_TITLE,
                     stamps={row.level.id: _stamp(row.level) for row in rows}),
    )


async def _level_or_404(session, level_id: int) -> Level:
    level = await session.scalar(select(Level).where(Level.id == level_id).execution_options(populate_existing=True))
    if level is None:
        raise PageNotFound("Уровень не найден.")
    return level


async def _direction(session, code: str) -> Direction | None:
    return await session.get(Direction, code) if code in DIRECTIONS else None


def _form_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(x) for x in value)
    return str(value)


def _level_values(level: Level) -> dict[str, str]:
    values = {f: _form_value(getattr(level, f)) for f in LEVEL_EDITABLE + LEVEL_SCHEDULE_FIELDS}
    alternative = configured_alternative(level)
    values.update({f"alt_{f}": _form_value((alternative or {}).get(f)) for f in ALTERNATIVE_FIELDS})
    values["alt_enabled"] = "1" if alternative else "0"
    return values


def _submitted_level_values(form, *, schedule_editable: bool, creating: bool = False) -> dict[str, str]:
    # Старый клиент может не отправлять сложность и ритм при редактировании.
    values = {f: str(form.get(f) or "") for f in LEVEL_EDITABLE if creating or f != "difficulty" or f in form}
    if schedule_editable:
        values.update({f: str(form.get(f) or "") for f in LEVEL_SCHEDULE_FIELDS if creating or f in form})
    values.update({f: str(form[f]) for f in ALTERNATIVE_FORM_FIELDS if f in form})
    return values


def _level_ctx(direction: Direction, level: Level, *, creating: bool = False, request_key: str = "", **extra):
    return {
        "level": level, "direction": direction, "stamp": "" if creating else _stamp(level),
        "creating": creating, "request_key": request_key, "can_edit_schedule": can_edit_schedule(level),
        "supports_alternative": supports_alternative(level), "difficulties": DIFFICULTY_TITLES, **extra,
    }


@router.get("/levels/new", response_class=HTMLResponse)
async def level_new_form(request: Request, session: DB, admin: CatalogWriter, direction: str = ""):
    selected = await _direction(session, direction)
    if selected is None:
        return RedirectResponse("/catalog/levels", status_code=303)
    level = await new_level_prototype(session, direction)
    return await _form_page(request, admin, "level_form.html", 200, **_level_ctx(
        selected, level, creating=True, request_key=secrets.token_hex(16), values=_level_values(level),
        errors={}, notice=None, error=None))


@router.post("/levels/new", response_class=HTMLResponse)
async def level_create(request: Request, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    direction = str(form.get("direction") or "")
    selected = await _direction(session, direction)
    if selected is None:
        return await _form_page(request, admin, "error.html", 422,
                                title="Направление не выбрано",
                                message="Выбери направление в разделе «Уровни» и повтори действие.")
    request_key = str(form.get("request_key") or "")
    values = _submitted_level_values(form, schedule_editable=True, creating=True)
    try:
        result = await create_level(session, direction, values, request_key)
        if result.changed:
            record_change(session, actor_id=admin.admin.id, action="catalog.level.create",
                          object_key=result.obj.id, now=get_clock(request).now())
        level_id = result.obj.id
        await session.commit()
    except (ValidationFailed, EditConflict) as exc:
        await session.rollback()
        selected = await _direction(session, direction)
        level = await new_level_prototype(session, direction)
        conflict = isinstance(exc, EditConflict)
        errors = {} if conflict else exc.errors
        error = exc.message if conflict else "Не сохранено: проверь поля с ошибками."
        if "request_key" in errors:
            request_key = secrets.token_hex(16)
            error = f"Не сохранено: {errors['request_key']}. Ключ формы обновлён, повтори сохранение."
        elif "position" in errors:
            error = f"Не сохранено: {errors['position']}."
        return await _form_page(request, admin, "level_form.html", 409 if conflict else 422, **_level_ctx(
            selected, level, creating=True, request_key=request_key,
            values={**_level_values(level), **values}, errors=errors, notice=None, error=error))
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Направление не найдено.") from None
    return RedirectResponse(f"/catalog/levels?{urlencode({'direction': direction, 'created': level_id})}#level-{level_id}",
                            status_code=303)


@router.get("/levels/{level_id}", response_class=HTMLResponse)
async def level_form(
    request: Request, level_id: int, session: DB, admin: CatalogReader, direction: str = "",
    saved: int | None = None, n: int = 0, same: int = 0,
):
    selected = await _direction(session, direction)
    if selected is None:
        return RedirectResponse("/catalog/levels", status_code=303)
    level = await _level_or_404(session, level_id)
    if level.direction_code != direction or not level.is_active:
        raise PageNotFound("Уровень не найден в выбранном направлении.")
    return await _form_page(request, admin, "level_form.html", 200, **_level_ctx(
        selected, level, values=_level_values(level), errors={}, error=None, notice=_saved_notice(saved, n, same)))


@router.post("/levels/{level_id}", response_class=HTMLResponse)
async def level_save(request: Request, level_id: int, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    direction = str(form.get("direction") or "")
    selected = await _direction(session, direction)
    if selected is None:
        return await _form_page(request, admin, "error.html", 422,
                                title="Направление не выбрано",
                                message="Выбери направление в разделе «Уровни» и повтори действие.")
    level = await _level_or_404(session, level_id)
    if level.direction_code != direction or not level.is_active:
        raise PageNotFound("Уровень не найден в выбранном направлении.")
    values = _submitted_level_values(form, schedule_editable=can_edit_schedule(level))
    stamp = str(form.get("updated_at") or "")
    try:
        result = await update_level(session, level_id, values, stamp, direction=direction)
        if result.changed:
            record_change(
                session, actor_id=admin.admin.id, action="catalog.level.update",
                object_key=level_id, now=get_clock(request).now(),
            )
        await session.commit()
    except (ValidationFailed, EditConflict) as exc:
        await session.rollback()
        level = await _level_or_404(session, level_id)
        if level.direction_code != direction or not level.is_active:
            raise PageNotFound("Уровень не найден в выбранном направлении.")
        selected = await _direction(session, direction)
        conflict = isinstance(exc, EditConflict)
        return await _form_page(request, admin, "level_form.html", 409 if conflict else 422, **_level_ctx(
            selected, level, values={**_level_values(level), **values}, errors={} if conflict else exc.errors,
            error=exc.message if conflict else "Не сохранено: проверь поля с ошибками.", notice=None,
            stamp_override=stamp))
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Уровень не найден.") from None
    return _redirect_saved(f"/catalog/levels/{level_id}", result, direction=direction)


async def _change_level_activity(request: Request, level_id: int, session: DB, admin: CatalogWriter, *, active: bool):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    direction = str(form.get("direction") or "")
    selected = await _direction(session, direction)
    if selected is None:
        return await _form_page(request, admin, "error.html", 422,
                                title="Направление не выбрано",
                                message="Выбери направление в разделе «Уровни» и повтори действие.")
    readiness = str(form.get("readiness") or "all")
    if readiness not in dict(READINESS_TABS):
        readiness = "all"
    confirmed = str(form.get("confirmed") or "") == "1"
    stamp = str(form.get("updated_at") or "")
    try:
        result = await set_level_active(session, level_id, direction, stamp, active=active, confirmed=confirmed)
        if not active and not confirmed and result.obj.is_active:
            return await _form_page(request, admin, "level_delete.html", 200,
                                    level=result.obj, direction=selected, readiness=readiness, stamp=_stamp(result.obj))
        if result.changed:
            record_change(session, actor_id=admin.admin.id,
                          action="catalog.level.restore" if active else "catalog.level.delete",
                          object_key=level_id, now=get_clock(request).now())
        await session.commit()
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Уровень не найден в выбранном направлении.") from None
    except EditConflict as exc:
        await session.rollback()
        query = {"direction": direction, "readiness": readiness}
        if active:
            query["removed"] = 1
        return await _form_page(request, admin, "error.html", 409,
                                title="Изменение уровня недоступно", message=exc.message,
                                levels_url=f"/catalog/levels?{urlencode(query)}")
    query = {"direction": direction, "readiness": "all" if active else readiness}
    if result.changed:
        query["activity_notice"] = "restored" if active else "deleted"
    anchor = f"#level-{level_id}" if active else ""
    return RedirectResponse(f"/catalog/levels?{urlencode(query)}{anchor}", status_code=303)


@router.post("/levels/{level_id}/delete", response_class=HTMLResponse)
async def level_delete(request: Request, level_id: int, session: DB, admin: CatalogWriter):
    return await _change_level_activity(request, level_id, session, admin, active=False)


@router.post("/levels/{level_id}/restore", response_class=HTMLResponse)
async def level_restore(request: Request, level_id: int, session: DB, admin: CatalogWriter):
    return await _change_level_activity(request, level_id, session, admin, active=True)


@router.post("/levels/{level_id}/reorder", response_class=JSONResponse)
async def level_reorder(request: Request, level_id: str, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    try:
        result = await reorder_levels(
            session, level_id, str(form.get("direction") or ""), str(form.get("target_id") or ""),
            str(form.get("expected_order") or ""), str(form.get("expected_versions") or ""),
        )
        if result.changed:
            record_change(session, actor_id=admin.admin.id, action="catalog.level.reorder",
                          object_key=int(level_id), now=get_clock(request).now())
        levels = [{"id": level.id, "position": level.position, "updated_at": _stamp(level)}
                  for level in result.levels]
        await session.commit()
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Уровень не найден в выбранном направлении.") from None
    except EditConflict as exc:
        await session.rollback()
        return JSONResponse({"message": exc.message}, status_code=409)
    except ValidationFailed as exc:
        await session.rollback()
        return JSONResponse({"message": " ".join(exc.errors.values())}, status_code=422)
    return JSONResponse({"levels": levels})


# ---------------------------------------------------------------- материалы

CONTENT_FILTERS = ("topic", "status", "role", "level", "page")


@router.get("/content", response_class=HTMLResponse)
async def content_page(
    request: Request, session: DB, admin: CatalogReader, topic: str = "", status: str = "", role: str = "", level: str = "",
    page: Annotated[int, Query(ge=1)] = 1, deleted: bool = False,
):
    level_id = int(level) if level.isdigit() and len(level) < 10 else None
    found = await list_content(session, topic or None, status or None, role or None, level_id, page, PAGE_SIZE)
    levels = await list_levels(session)
    query = {k: v for k, v in {"topic": topic, "status": status, "role": role, "level": level}.items() if v}
    return templates.TemplateResponse(
        request, "catalog_content.html",
        page_context(admin, found=found, levels=levels, topic=topic, status=status, role=role, level=level,
                     query=urlencode(query), topics=CONTENT_TOPICS, roles=CONTENT_ROLES, statuses=CONTENT_STATUSES,
                     topic_title=TOPIC_TITLE, role_title=ROLE_TITLE, status_title=STATUS_TITLE,
                     source_title=SOURCE_TITLE, item_url=item_url, filters={**query, "page": found.page},
                     stamps={row.item.id: _stamp(row.item) for row in found.rows},
                     notice="Материал удалён." if deleted else None),
    )


async def _item_or_404(session, item_id: int) -> ContentItem:
    item = await session.scalar(
        select(ContentItem).where(ContentItem.id == item_id).execution_options(populate_existing=True))
    if item is None:
        raise PageNotFound("Материал не найден.")
    return item


async def _content_ctx(session, item: ContentItem | None, **extra):
    """Контекст формы; item=None — форма добавления."""
    level = await session.get(Level, item.level_id) if item is not None and item.level_id else None
    topics = LIBRARY_TOPICS
    if item is not None and item.level_id is None and item.topic not in topics:
        topics = (*topics, item.topic)
    levels = [row for row in await list_levels(session) if row.level.is_active or (level and row.level.id == level.id)]
    return {"item": item, "level": level, "stamp": _stamp(item) if item is not None else "",
            "statuses": CONTENT_STATUSES, "levels": levels, "topics": topics, "sources": CONTENT_SOURCES,
            "level_roles": LEVEL_CONTENT_ROLES, "library_roles": LIBRARY_CONTENT_ROLES,
            "topic_title": TOPIC_TITLE, "role_title": ROLE_TITLE, "status_title": STATUS_TITLE,
            "source_title": SOURCE_TITLE, **extra}


def _submitted_content_values(form) -> dict[str, str]:
    values = {f: str(form.get(f) or "") for f in CONTENT_FIELDS}
    # Тему материала уровня форма не отправляет; старый клиент не знает о размещении.
    values.update({f: str(form[f]) for f in CONTENT_PLACEMENT if f in form})
    return values


@router.get("/content/new", response_class=HTMLResponse)
async def content_new_form(request: Request, session: DB, admin: CatalogWriter, level: str = ""):
    selected = await session.get(Level, int(level)) if level.isdigit() and len(level) < 10 else None
    if selected is not None and not selected.is_active:
        selected = None
    values = {"status": "preparing", "source_type": "guide", "role": "how" if selected else "library",
              "level_id": str(selected.id) if selected else "", "topic": selected.direction_code if selected else ""}
    return await _form_page(request, admin, "content_form.html", 200, **await _content_ctx(
        session, None, values=values, errors={}, error=None, notice=None, request_key=secrets.token_hex(16)))


@router.post("/content/new", response_class=HTMLResponse)
async def content_create(request: Request, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    values = _submitted_content_values(form)
    request_key = str(form.get("request_key") or "")
    try:
        result = await create_content(session, values, request_key)
        item_id = result.obj.id
        if result.changed:
            record_change(session, actor_id=admin.admin.id, action="catalog.content.create",
                          object_key=item_id, now=get_clock(request).now())
        await session.commit()
    except (ValidationFailed, EditConflict) as exc:
        await session.rollback()
        conflict = isinstance(exc, EditConflict)
        errors = {} if conflict else exc.errors
        error = exc.message if conflict else "Не сохранено: проверь поля с ошибками."
        if "request_key" in errors:
            request_key = secrets.token_hex(16)
            error = "Не сохранено: ключ формы обновлён, повтори сохранение."
        return await _form_page(request, admin, "content_form.html", 409 if conflict else 422, **await _content_ctx(
            session, None, values=values, errors=errors, error=error, notice=None, request_key=request_key))
    return RedirectResponse(f"/catalog/content/{item_id}?created=1", status_code=303)


@router.get("/content/{item_id}", response_class=HTMLResponse)
async def content_form(
    request: Request, item_id: int, session: DB, admin: CatalogReader, saved: int | None = None, same: int = 0,
    created: bool = False,
):
    item = await _item_or_404(session, item_id)
    values = {f: _form_value(getattr(item, f)) for f in CONTENT_FIELDS + CONTENT_PLACEMENT}
    notice = "Материал добавлен." if created else None if not saved else (
        "Без изменений: значения совпадают с сохранёнными." if same
        else "Сохранено. Ученики увидят изменение сразу.")
    return await _form_page(request, admin, "content_form.html", 200, **await _content_ctx(
        session, item, values=values, errors={}, error=None, notice=notice))


@router.post("/content/{item_id}", response_class=HTMLResponse)
async def content_save(request: Request, item_id: int, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    values = _submitted_content_values(form)
    stamp = str(form.get("updated_at") or "")
    await _item_or_404(session, item_id)
    try:
        result = await update_content(session, item_id, values, stamp)
        if result.changed:
            record_change(
                session, actor_id=admin.admin.id, action="catalog.content.update",
                object_key=item_id, now=get_clock(request).now(),
            )
        await session.commit()
    except (ValidationFailed, EditConflict) as exc:
        await session.rollback()
        item = await _item_or_404(session, item_id)
        conflict = isinstance(exc, EditConflict)
        current = {f: _form_value(getattr(item, f)) for f in CONTENT_PLACEMENT}
        return await _form_page(request, admin, "content_form.html", 409 if conflict else 422, **await _content_ctx(
            session, item, values={**current, **values}, errors={} if conflict else exc.errors, notice=None,
            stamp_override=stamp,
            error=exc.message if conflict else "Не сохранено: проверь поля с ошибками."))
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Материал не найден.") from None
    return _redirect_saved(f"/catalog/content/{item_id}", result)


@router.post("/content/{item_id}/delete", response_class=HTMLResponse)
async def content_delete(request: Request, item_id: int, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    filters = {k: str(form[k]) for k in CONTENT_FILTERS if form.get(k)}
    if not filters.get("page", "1").isdigit():
        filters.pop("page")
    confirmed = str(form.get("confirmed") or "") == "1"
    try:
        result = await delete_content(session, item_id, str(form.get("updated_at") or ""), confirmed=confirmed)
        if not result.changed:
            return await _form_page(request, admin, "content_delete.html", 200, item=result.obj,
                                    stamp=_stamp(result.obj), filters=filters, query=urlencode(filters))
        record_change(session, actor_id=admin.admin.id, action="catalog.content.delete",
                      object_key=item_id, now=get_clock(request).now())
        await session.commit()
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Материал не найден: возможно, его уже удалили.") from None
    except EditConflict as exc:
        await session.rollback()
        return await _form_page(request, admin, "error.html", 409,
                                title="Материал не удалён", message=exc.message)
    return RedirectResponse(f"/catalog/content?{urlencode({**filters, 'deleted': 1})}", status_code=303)


# ---------------------------------------------------------------- мини-челленджи

@router.get("/challenges", response_class=HTMLResponse)
async def challenges_page(request: Request, session: DB, admin: CatalogReader):
    return templates.TemplateResponse(
        request, "catalog_challenges.html", page_context(admin, rows=await list_challenges(session)))


async def _challenge_or_404(session, challenge_id: int) -> MiniChallenge:
    ch = await session.scalar(
        select(MiniChallenge).where(MiniChallenge.id == challenge_id).execution_options(populate_existing=True))
    if ch is None:
        raise PageNotFound("Челлендж не найден.")
    return ch


@router.get("/challenges/{challenge_id}", response_class=HTMLResponse)
async def challenge_form(
    request: Request, challenge_id: int, session: DB, admin: CatalogReader, saved: int | None = None, same: int = 0,
):
    ch = await _challenge_or_404(session, challenge_id)
    notice = None if not saved else ("Без изменений: значения совпадают с сохранёнными." if same
                                     else "Сохранено. Новый текст увидят ученики.")
    return await _form_page(request, admin, "challenge_form.html", 200, ch=ch, stamp=_stamp(ch),
                            values={"text": ch.text}, errors={}, error=None, notice=notice)


@router.post("/challenges/{challenge_id}", response_class=HTMLResponse)
async def challenge_save(request: Request, challenge_id: int, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    values = {"text": str(form.get("text") or "")}
    stamp = str(form.get("updated_at") or "")
    await _challenge_or_404(session, challenge_id)
    try:
        result = await update_challenge(session, challenge_id, values, stamp)
        if result.changed:
            record_change(
                session, actor_id=admin.admin.id, action="catalog.challenge.update",
                object_key=challenge_id, now=get_clock(request).now(),
            )
        await session.commit()
    except (ValidationFailed, EditConflict) as exc:
        await session.rollback()
        ch = await _challenge_or_404(session, challenge_id)
        conflict = isinstance(exc, EditConflict)
        return await _form_page(request, admin, "challenge_form.html", 409 if conflict else 422, ch=ch,
                                stamp=stamp, values=values, errors={} if conflict else exc.errors, notice=None,
                                error=exc.message if conflict else "Не сохранено: проверь поля с ошибками.")
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Челлендж не найден.") from None
    return _redirect_saved(f"/catalog/challenges/{challenge_id}", result)


# ---------------------------------------------------------------- шаблоны сообщений

@router.get("/texts", response_class=HTMLResponse)
async def texts_page(
    request: Request, session: DB, admin: CatalogReader, q: str = "", prefix: str = "", page: Annotated[int, Query(ge=1)] = 1,
):
    found = await list_bot_texts(session, q, prefix or None, page, PAGE_SIZE)
    query = urlencode({k: v for k, v in {"q": q.strip(), "prefix": prefix}.items() if v})
    return templates.TemplateResponse(
        request, "catalog_texts.html", page_context(admin, found=found, q=q.strip(), prefix=prefix, query=query))


async def _text_or_404(session, key: str) -> BotText:
    text = await session.scalar(select(BotText).where(BotText.key == key).execution_options(populate_existing=True))
    if text is None:
        raise PageNotFound("Шаблон не найден.")
    return text


def _text_ctx(text: BotText, **extra):
    return {"t": text, "stamp": _stamp(text), "placeholders": bot_text_placeholders(text.key, text.body),
            "has_seed": text.key in _SEED_BODIES, **extra}


@router.get("/texts/{key}", response_class=HTMLResponse)
async def text_form(request: Request, key: str, session: DB, admin: CatalogReader, saved: int | None = None, same: int = 0):
    text = await _text_or_404(session, key)
    notice = None if not saved else ("Без изменений: значения совпадают с сохранёнными." if same
                                     else "Сохранено. Бот использует новый текст сразу.")
    return await _form_page(request, admin, "text_form.html", 200, **_text_ctx(
        text, values={"body": text.body}, errors={}, error=None, notice=notice))


@router.post("/texts/{key}", response_class=HTMLResponse)
async def text_save(request: Request, key: str, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    values = {"body": str(form.get("body") or "")}
    stamp = str(form.get("updated_at") or "")
    await _text_or_404(session, key)
    try:
        result = await update_bot_text(session, key, values["body"], stamp)
        if result.changed:
            record_change(
                session, actor_id=admin.admin.id, action="catalog.text.update",
                object_key=key, now=get_clock(request).now(),
            )
        await session.commit()
    except (ValidationFailed, EditConflict) as exc:
        await session.rollback()
        text = await _text_or_404(session, key)
        conflict = isinstance(exc, EditConflict)
        return await _form_page(request, admin, "text_form.html", 409 if conflict else 422, **_text_ctx(
            text, values=values, errors={} if conflict else exc.errors, notice=None, stamp_override=stamp,
            error=exc.message if conflict else "Не сохранено: проверь поле с ошибкой."))
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Шаблон не найден.") from None
    return _redirect_saved(f"/catalog/texts/{key}", result)
