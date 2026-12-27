"""Каталог программы: уровни (просмотр и правка). Материалы, тексты и челленджи — в своих routes_*."""

import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select

from natrium.admin.common import (
    DB, CatalogReader, CatalogWriter, LevelId, PageNotFound, check_csrf, get_clock, page_context, templates,
)
from natrium.models import Direction, Level
from natrium.models.catalog import DIRECTIONS
from natrium.services.admins import Permission, permissions_for, record_change
from natrium.services.catalog import RETIRED_LEVEL_KEYS
from natrium.services.catalog_admin import (
    ALTERNATIVE_FORM_FIELDS,
    DIFFICULTY_TITLES,
    LEVEL_EDITABLE,
    LEVEL_SCHEDULE_FIELDS,
    CatalogNotFound,
    EditConflict,
    EditResult,
    ValidationFailed,
    list_levels,
    can_edit_schedule,
    create_level,
    count_levels_by_activity,
    set_level_active,
    list_level_students,
    list_level_materials,
    reorder_levels,
    new_level_prototype,
    update_level,
)
from natrium.services.content import item_ready
from natrium.services.level_variants import ALTERNATIVE_FIELDS, configured_alternative, supports_alternative

router = APIRouter(prefix="/catalog")

ROLE_TITLE = {"why": "Зачем", "how": "Как", "deep": "Глубже", "library": "Библиотека", "onboarding": "Знакомство"}
SOURCE_TITLE = {"guide": "Руководство", "telegram_post": "Пост в Telegram", "podcast": "Подкаст",
                "card": "Карточка", "video": "Видео", "template": "Шаблон", "research": "Исследование"}


LEVEL_CONFLICT = (
    "Не сохранено: за это время уровень изменили в другом окне. Твой ввод на месте, внизу показано, чем он "
    "отличается от сохранённого. «Сохранить» запишет твою версию, «Отменить правки» вернёт сохранённую."
)


def _stamp(obj) -> str:
    return obj.updated_at.isoformat()


def _plural(number: int, forms: tuple[str, str, str]) -> str:
    last, last2 = number % 10, number % 100
    if last == 1 and last2 != 11:
        return forms[0]
    return forms[1] if 2 <= last <= 4 and not 12 <= last2 <= 14 else forms[2]


def _saved_notice(saved: int | None, n: int, same: int, next_week: int = 0) -> str | None:
    """Уведомление после PRG-редиректа (`saved=1`): n учеников видят новый текст, next_week ждут новую нагрузку."""
    if not saved:
        return None
    if same:
        return "Без изменений: значения совпадают с сохранёнными."
    done = ["Сохранено."]
    if n:
        done.append(f"Это уже {_plural(n, ('видит', 'видят', 'видят'))} {n} "
                    f"{_plural(n, ('ученик', 'ученика', 'учеников'))}.")
    if next_week:
        word = _plural(next_week, ("ученика", "учеников", "учеников"))
        done.append(f"Новая нагрузка начнёт действовать со следующей недели у {next_week} {word}.")
    if not n and not next_week:
        done.append("У текущих учеников ничего не изменилось.")
    return " ".join(done)


def _redirect_saved(base: str, result: EditResult, **extra) -> RedirectResponse:
    query = {"saved": 1, "n": result.assignments_updated, **extra}
    if result.terms_next_week:
        query["w"] = result.terms_next_week
    if not result.changed:
        query["same"] = 1
    return RedirectResponse(f"{base}?{urlencode(query)}", status_code=303)


async def _form_page(request, admin, template, status_code, **ctx):
    return templates.TemplateResponse(request, template, page_context(admin, **ctx), status_code=status_code)


async def _level_page(request, session, admin, status_code, direction: Direction, level: Level, **ctx):
    """Редактор уровня: форма плюс путь, материалы и предпросмотр."""
    from natrium.admin.routes_editor import editor_context  # routes_editor берёт помощники отсюда

    creating = ctx.get("creating", False)
    extra = await editor_context(
        request, session, admin, direction, level, creating=creating,
        can_write=Permission.CATALOG_WRITE in permissions_for(admin.admin.role),
    )
    return await _form_page(
        request, admin, "level_form.html", status_code, **_level_ctx(direction, level, **ctx), **extra)


@router.get("")
async def catalog_index(admin: CatalogReader) -> RedirectResponse:
    return RedirectResponse("/catalog/levels", status_code=303)


# ---------------------------------------------------------------- уровни

@router.get("/levels", response_class=HTMLResponse)
async def levels_page(
    request: Request, session: DB, admin: CatalogReader, direction: str = "",
    created: int | None = None, error: str | None = None, removed: bool = False,
    activity_notice: str = "",
):
    directions = list((await session.scalars(select(Direction).where(Direction.code.in_(DIRECTIONS))
                                            .order_by(Direction.position))).all())
    if not any(d.code == direction for d in directions):
        direction = directions[0].code if directions else ""
    rows = await list_levels(session, direction, removed=removed) if direction else []
    active_count, removed_count = await count_levels_by_activity(session, direction) if direction else (0, 0)
    # На строке: сколько материалов у уровня и сколько из них ученик пока не увидит целиком.
    materials = {
        level_id: (len(items), sum(not item_ready(item) for item in items))
        for level_id, items in (await list_level_materials(session, [row.level.id for row in rows])).items()
    }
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
                     created=created, error=error, notice=notice, students_by_level=students_by_level,
                     removed=removed, active_count=active_count, removed_count=removed_count,
                     activity_notice=activity_notice, retired_keys=RETIRED_LEVEL_KEYS,
                     difficulties=DIFFICULTY_TITLES, materials=materials,
                     alternatives={row.level.id: alternative["title"] for row in rows
                                   if (alternative := configured_alternative(row.level))},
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
    return await _level_page(
        request, session, admin, 200, selected, level, creating=True, request_key=secrets.token_hex(16),
        values=_level_values(level), errors={}, notice=None, error=None)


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
        return await _level_page(
            request, session, admin, 409 if conflict else 422, selected, level, creating=True, request_key=request_key,
            values={**_level_values(level), **values}, errors=errors, notice=None, error=error)
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Направление не найдено.") from None
    return RedirectResponse(f"/catalog/levels?{urlencode({'direction': direction, 'created': level_id})}#level-{level_id}",
                            status_code=303)


@router.get("/levels/{level_id}", response_class=HTMLResponse)
async def level_form(
    request: Request, level_id: LevelId, session: DB, admin: CatalogReader, direction: str = "",
    saved: int | None = None, n: int = 0, same: int = 0, w: int = 0,
):
    selected = await _direction(session, direction)
    if selected is None:
        return RedirectResponse("/catalog/levels", status_code=303)
    level = await _level_or_404(session, level_id)
    if level.direction_code != direction or not level.is_active:
        raise PageNotFound("Уровень не найден в выбранном направлении.")
    return await _level_page(
        request, session, admin, 200, selected, level, values=_level_values(level), errors={}, error=None,
        notice=_saved_notice(saved, n, same, w))


@router.post("/levels/{level_id}", response_class=HTMLResponse)
async def level_save(request: Request, level_id: LevelId, session: DB, admin: CatalogWriter):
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
        return await _level_page(
            request, session, admin, 409 if conflict else 422, selected, level,
            values={**_level_values(level), **values}, errors={} if conflict else exc.errors,
            error=LEVEL_CONFLICT if conflict else "Не сохранено: проверь поля с ошибками.", notice=None,
            # После конфликта форма получает свежую версию: полоса показывает отличия от неё,
            # и повторное сохранение — осознанная замена, а не тупик.
            stamp_override=None if conflict else stamp)
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Уровень не найден.") from None
    return _redirect_saved(f"/catalog/levels/{level_id}", result, direction=direction)


async def _change_level_activity(request: Request, level_id: LevelId, session: DB, admin: CatalogWriter, *, active: bool):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    direction = str(form.get("direction") or "")
    selected = await _direction(session, direction)
    if selected is None:
        return await _form_page(request, admin, "error.html", 422,
                                title="Направление не выбрано",
                                message="Выбери направление в разделе «Уровни» и повтори действие.")
    confirmed = str(form.get("confirmed") or "") == "1"
    stamp = str(form.get("updated_at") or "")
    try:
        result = await set_level_active(session, level_id, direction, stamp, active=active, confirmed=confirmed)
        if not active and not confirmed and result.obj.is_active:
            return await _form_page(request, admin, "level_delete.html", 200,
                                    level=result.obj, direction=selected, stamp=_stamp(result.obj))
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
        query = {"direction": direction}
        if active:
            query["removed"] = 1
        return await _form_page(request, admin, "error.html", 409,
                                title="Изменение уровня недоступно", message=exc.message,
                                levels_url=f"/catalog/levels?{urlencode(query)}")
    query = {"direction": direction}
    if result.changed:
        query["activity_notice"] = "restored" if active else "deleted"
    anchor = f"#level-{level_id}" if active else ""
    return RedirectResponse(f"/catalog/levels?{urlencode(query)}{anchor}", status_code=303)


@router.post("/levels/{level_id}/delete", response_class=HTMLResponse)
async def level_delete(request: Request, level_id: LevelId, session: DB, admin: CatalogWriter):
    return await _change_level_activity(request, level_id, session, admin, active=False)


@router.post("/levels/{level_id}/restore", response_class=HTMLResponse)
async def level_restore(request: Request, level_id: LevelId, session: DB, admin: CatalogWriter):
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
