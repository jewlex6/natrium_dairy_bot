"""Каталог программы: уровни, материалы, мини-челленджи, шаблоны сообщений (просмотр и правка)."""

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from natrium.admin.common import (
    DB, PAGE_SIZE, CatalogReader, CatalogWriter, PageNotFound, check_csrf, get_clock, page_context, templates,
)
from natrium.models import BotText, ContentItem, Direction, Level, MiniChallenge
from natrium.models.catalog import CONTENT_ROLES, CONTENT_STATUSES, CONTENT_TOPICS, DIRECTIONS
from natrium.services.admins import record_change
from natrium.services.catalog_admin import (
    ALTERNATIVE_FORM_FIELDS,
    DIFFICULTY_TITLES,
    LEVEL_EDITABLE,
    CatalogNotFound,
    EditConflict,
    EditResult,
    ValidationFailed,
    bot_text_placeholders,
    list_bot_texts,
    list_challenges,
    list_content,
    list_levels,
    move_level,
    update_bot_text,
    update_challenge,
    update_content,
    update_level,
)
from natrium.services.level_variants import ALTERNATIVE_FIELDS, configured_alternative, supports_alternative
from natrium.seed.texts_data import BOT_TEXTS

router = APIRouter(prefix="/catalog")

CONTENT_FIELDS = ("title", "body", "url", "status", "position")
TOPIC_TITLE = {"nutrition": "Питание", "sleep": "Сон", "activity": "Активность", "habits": "Привычки",
               "onboarding": "Знакомство"}
ROLE_TITLE = {"why": "Зачем", "how": "Как", "deep": "Глубже", "library": "Библиотека", "onboarding": "Знакомство"}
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


def _redirect_saved(base: str, result: EditResult) -> RedirectResponse:
    query = {"saved": 1, "n": result.assignments_updated}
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
    moved: int | None = None, error: str | None = None,
):
    rows = await list_levels(session, direction if direction in DIRECTIONS else None, readiness)
    directions = list((await session.scalars(select(Direction).order_by(Direction.position))).all())
    return templates.TemplateResponse(
        request, "catalog_levels.html",
        page_context(admin, rows=rows, directions=directions, direction=direction if direction in DIRECTIONS else "",
                     readiness=readiness if readiness in dict(READINESS_TABS) else "all", tabs=READINESS_TABS,
                     moved=moved, error=error),
    )


async def _level_or_404(session, level_id: int) -> Level:
    level = await session.scalar(select(Level).where(Level.id == level_id).execution_options(populate_existing=True))
    if level is None:
        raise PageNotFound("Уровень не найден.")
    return level


async def _level_ctx(session, level: Level, **extra):
    direction = await session.get(Direction, level.direction_code)
    return {
        "level": level, "direction": direction, "stamp": _stamp(level),
        "supports_alternative": supports_alternative(level), "difficulties": DIFFICULTY_TITLES, **extra,
    }


@router.get("/levels/{level_id}", response_class=HTMLResponse)
async def level_form(
    request: Request, level_id: int, session: DB, admin: CatalogReader, saved: int | None = None, n: int = 0, same: int = 0,
):
    level = await _level_or_404(session, level_id)
    values = {f: _form_value(getattr(level, f)) for f in LEVEL_EDITABLE}
    alternative = configured_alternative(level)
    values.update({f"alt_{f}": _form_value((alternative or {}).get(f)) for f in ALTERNATIVE_FIELDS})
    values["alt_enabled"] = "1" if alternative else "0"
    return await _form_page(
        request, admin, "level_form.html", 200,
        **await _level_ctx(session, level, values=values, errors={}, error=None, notice=_saved_notice(saved, n, same)),
    )


def _form_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(x) for x in value)
    return str(value)


@router.post("/levels/{level_id}", response_class=HTMLResponse)
async def level_save(request: Request, level_id: int, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    # Сложность, которой нет в форме вовсе (старый клиент), не меняется; пустая — ошибка валидации.
    values = {f: str(form.get(f) or "") for f in LEVEL_EDITABLE if f != "difficulty" or "difficulty" in form}
    values.update({f: str(form[f]) for f in ALTERNATIVE_FORM_FIELDS if f in form})
    stamp = str(form.get("updated_at") or "")
    await _level_or_404(session, level_id)
    try:
        result = await update_level(session, level_id, values, stamp)
        if result.changed:
            record_change(
                session, actor_id=admin.admin.id, action="catalog.level.update",
                object_key=level_id, now=get_clock(request).now(),
            )
        await session.commit()
    except ValidationFailed as exc:
        await session.rollback()
        level = await _level_or_404(session, level_id)
        return await _form_page(request, admin, "level_form.html", 422, **await _level_ctx(
            session, level, values=values, errors=exc.errors, error="Не сохранено: проверь поля с ошибками.",
            notice=None, stamp_override=stamp))
    except EditConflict as exc:
        await session.rollback()
        level = await _level_or_404(session, level_id)
        return await _form_page(request, admin, "level_form.html", 409, **await _level_ctx(
            session, level, values=values, errors={}, error=exc.message, notice=None, stamp_override=stamp))
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Уровень не найден.") from None
    return _redirect_saved(f"/catalog/levels/{level_id}", result)


@router.post("/levels/{level_id}/move")
async def level_move(
    request: Request, level_id: int, session: DB, admin: CatalogWriter, csrf_token: Annotated[str, Form()] = "",
    target_position: Annotated[int, Form()] = 0, expected_position: Annotated[int, Form()] = 0,
    direction: Annotated[str, Form()] = "", readiness: Annotated[str, Form()] = "all",
):
    check_csrf(admin.csrf_token, csrf_token)
    back = {"direction": direction, "readiness": readiness}
    try:
        result = await move_level(session, level_id, target_position, expected_position)
        if result.changed:
            record_change(
                session, actor_id=admin.admin.id, action="catalog.level.move",
                object_key=level_id, now=get_clock(request).now(),
            )
        await session.commit()
    except (ValidationFailed, EditConflict) as exc:
        await session.rollback()
        message = exc.message if isinstance(exc, EditConflict) else next(iter(exc.errors.values()))
        return RedirectResponse(f"/catalog/levels?{urlencode({**back, 'error': message})}", status_code=303)
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Уровень не найден.") from None
    return RedirectResponse(f"/catalog/levels?{urlencode({**back, 'moved': level_id})}#level-{level_id}", status_code=303)


# ---------------------------------------------------------------- материалы

@router.get("/content", response_class=HTMLResponse)
async def content_page(
    request: Request, session: DB, admin: CatalogReader, topic: str = "", status: str = "", role: str = "", level: str = "",
    page: Annotated[int, Query(ge=1)] = 1,
):
    level_id = int(level) if level.isdigit() and len(level) < 10 else None
    found = await list_content(session, topic or None, status or None, role or None, level_id, page, PAGE_SIZE)
    levels = await list_levels(session)
    query = {k: v for k, v in {"topic": topic, "status": status, "role": role, "level": level}.items() if v}
    return templates.TemplateResponse(
        request, "catalog_content.html",
        page_context(admin, found=found, levels=levels, topic=topic, status=status, role=role, level=level,
                     query=urlencode(query), topics=CONTENT_TOPICS, roles=CONTENT_ROLES, statuses=CONTENT_STATUSES,
                     topic_title=TOPIC_TITLE, role_title=ROLE_TITLE, status_title=STATUS_TITLE),
    )


async def _item_or_404(session, item_id: int) -> ContentItem:
    item = await session.scalar(
        select(ContentItem).where(ContentItem.id == item_id).execution_options(populate_existing=True))
    if item is None:
        raise PageNotFound("Материал не найден.")
    return item


async def _content_ctx(session, item: ContentItem, **extra):
    level = await session.get(Level, item.level_id) if item.level_id else None
    return {"item": item, "level": level, "stamp": _stamp(item), "statuses": CONTENT_STATUSES,
            "topic_title": TOPIC_TITLE, "role_title": ROLE_TITLE, "status_title": STATUS_TITLE, **extra}


@router.get("/content/{item_id}", response_class=HTMLResponse)
async def content_form(
    request: Request, item_id: int, session: DB, admin: CatalogReader, saved: int | None = None, same: int = 0,
):
    item = await _item_or_404(session, item_id)
    values = {f: _form_value(getattr(item, f)) for f in CONTENT_FIELDS}
    notice = None if not saved else ("Без изменений: значения совпадают с сохранёнными." if same
                                     else "Сохранено. Ученики увидят изменение сразу.")
    return await _form_page(request, admin, "content_form.html", 200, **await _content_ctx(
        session, item, values=values, errors={}, error=None, notice=notice))


@router.post("/content/{item_id}", response_class=HTMLResponse)
async def content_save(request: Request, item_id: int, session: DB, admin: CatalogWriter):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    values = {f: str(form.get(f) or "") for f in CONTENT_FIELDS}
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
        return await _form_page(request, admin, "content_form.html", 409 if conflict else 422, **await _content_ctx(
            session, item, values=values, errors={} if conflict else exc.errors, notice=None, stamp_override=stamp,
            error=exc.message if conflict else "Не сохранено: проверь поля с ошибками."))
    except CatalogNotFound:
        await session.rollback()
        raise PageNotFound("Материал не найден.") from None
    return _redirect_saved(f"/catalog/content/{item_id}", result)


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
