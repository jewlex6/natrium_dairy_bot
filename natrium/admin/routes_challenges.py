"""Мини-челленджи по направлениям: два места у каждого уровня и живой экран ученика (static/challenges.js).

Направление сохраняется одной формой. У места `<уровень>:<неделя>`: `on`, `text`, `points` и `orig_on`, `orig_text`,
`orig_points` — что было на странице при открытии. Пишется только изменённое.
"""

import re
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select

from natrium.admin.common import (
    DB, CatalogReader, CatalogWriter, PageNotFound, check_csrf, get_clock, page_context, preview_available,
    templates,
)
from natrium.bot.challenge_view import build_challenges_message
from natrium.models import Assignment, Direction, DirectionWeek, Level, LevelChallenge
from natrium.services import challenge_editor as editor
from natrium.services.admins import Permission, permissions_for, record_change
from natrium.services.catalog_admin import DIFFICULTY_TITLES, ValidationFailed
from natrium.services.challenges import DEFAULT_POINTS, MAX_POINTS, WEEKS
from natrium.services.progression import latest_week
from natrium.services.screen_preview import PreviewView, preview_screens

router = APIRouter(prefix="/catalog/challenges")

CONFLICT = (
    "Не сохранено ничего: пока ты редактируешь, часть мест изменили в другом окне. Твой ввод на месте, "
    "чужой вариант показан под ним. «Сохранить» запишет твою версию, «Отменить правки» вернёт сохранённую."
)
_PLACE_RE = re.compile(r"on:(\d{1,9}):([12])")


def _count(number: int) -> str:
    last, last2 = number % 10, number % 100
    word = "место" if last == 1 and last2 != 11 else "места" if 2 <= last <= 4 and not 12 <= last2 <= 14 else "мест"
    return f"{number} {word}"


async def _directions(session) -> list[Direction]:
    return list(await session.scalars(select(Direction).order_by(Direction.position)))


def _direction(directions: list[Direction], code: str) -> Direction:
    if not code and directions:
        return directions[0]
    for direction in directions:
        if direction.code == code:
            return direction
    raise PageNotFound("Такого направления нет.")


def _submitted(form) -> dict[tuple[int, int], tuple[editor.Draft, editor.Draft]]:
    """{(уровень, неделя): (ввод, что было на странице)}."""
    found = {}
    for name in form:
        if match := _PLACE_RE.fullmatch(name):
            key = f"{match[1]}:{match[2]}"
            found[int(match[1]), int(match[2])] = tuple(
                editor.Draft(form.get(f"{prefix}on:{key}") == "1", str(form.get(f"{prefix}text:{key}") or ""),
                             str(form.get(f"{prefix}points:{key}") or ""))
                for prefix in ("", "orig_"))
    return found


def _place(level_id: int, week: int, row: LevelChallenge | None, *, draft: editor.Draft | None = None,
           orig: editor.Draft | None = None, errors: dict[str, str] | None = None,
           theirs: editor.Place | None = None) -> dict:
    saved = editor.saved_draft(editor.place_of(row))
    draft, factory = draft or saved, editor.factory_of(row)
    key = f"{level_id}:{week}"
    return {
        "key": key, "week": week, "on": draft.on, "text": draft.text, "points": draft.points,
        "orig": orig or saved, "factory": factory,
        "modified": factory is not None and draft.state != editor.saved_draft(factory).state,
        "errors": {field: (errors or {}).get(f"{field}:{key}") for field in ("text", "points")},
        "theirs": theirs,
    }


async def _page(
    request: Request, session, admin, code: str, *, status_code: int = 200, submitted: dict | None = None,
    errors: dict[str, str] | None = None, conflicts: dict | None = None, notice: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    directions = await _directions(session)
    direction = _direction(directions, code)
    levels, students = await editor.challenge_levels(session, direction.code)
    rows = await editor.load_places(session, [level.id for level in levels])
    cards = []
    for level in levels:
        places = []
        for week in WEEKS:
            key = (level.id, week)
            kept = {}
            if submitted and key in submitted and submitted[key][0].state != submitted[key][1].state:
                draft, orig = submitted[key]  # непринятый ввод остаётся на месте
                if theirs := (conflicts or {}).get(key):
                    # Следующее сохранение идёт уже поверх чужой версии.
                    kept = {"draft": draft, "theirs": theirs}
                else:
                    kept = {"draft": draft, "orig": orig, "errors": errors}
            places.append(_place(level.id, week, rows.get(key), **kept))
        cards.append({"level": level, "students": students.get(level.id, 0), "places": places})
    return templates.TemplateResponse(
        request, "catalog_challenges.html",
        page_context(
            admin, directions=directions, direction=direction, cards=cards,
            empty=await editor.empty_places(session), difficulties=DIFFICULTY_TITLES, notice=notice, error=error,
            unsaved=bool(error), can_write=Permission.CATALOG_WRITE in permissions_for(admin.admin.role),
            preview_available=preview_available(request), url=f"/catalog/challenges?direction={direction.code}",
            default_points=DEFAULT_POINTS, max_points=MAX_POINTS, text_limit=editor.TEXT_LIMIT,
        ),
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
async def challenges_page(
    request: Request, session: DB, admin: CatalogReader, direction: str = "", saved: int | None = None,
):
    notice = None
    if saved is not None:
        notice = f"Сохранено: {_count(saved)}." if saved else "Изменений не было."
    return await _page(request, session, admin, direction, notice=notice)


@router.post("", response_class=HTMLResponse)
async def challenges_save(request: Request, session: DB, admin: CatalogWriter, direction: str = ""):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    code = _direction(await _directions(session), direction).code
    submitted = _submitted(form)
    try:
        saved = await editor.save_places(session, code, submitted)
        for level_id, week in saved:
            record_change(session, actor_id=admin.admin.id, action="catalog.challenge.update",
                          object_key=f"{level_id}:{week}", now=get_clock(request).now())
        await session.commit()
    except ValidationFailed as exc:
        await session.rollback()
        return await _page(request, session, admin, code, status_code=422, submitted=submitted, errors=exc.errors,
                           error=exc.errors.get("places") or "Не сохранено ничего: проверь поля с ошибками.")
    except editor.PlacesConflict as exc:
        await session.rollback()
        return await _page(request, session, admin, code, status_code=409, submitted=submitted,
                           conflicts=exc.places, error=CONFLICT)
    query = urlencode({"direction": code, "saved": len(saved)})
    return RedirectResponse(f"/catalog/challenges?{query}", status_code=303)


# ---------------------------------------------------------------- предпросмотр

@router.post("/preview", response_class=JSONResponse)
async def challenges_preview(request: Request, session: DB, admin: CatalogReader, direction: str = ""):
    """Главная и сообщение бота у ученика-образца на выбранном уровне и неделе; в базе ничего не остаётся."""
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    code = _direction(await _directions(session), direction).code
    try:
        week = int(str(form.get("week") or 1))
        level_id = int(str(form.get("level") or 0))
    except ValueError:
        week = level_id = 0
    level = await session.get(Level, level_id) if 0 < level_id < 2**31 else None
    if level is None or level.direction_code != code or week not in WEEKS:
        raise PageNotFound("Уровень не найден в выбранном направлении.")
    level_key, position = level.key, level.position

    drafts, errors = {}, {}
    for key, (draft, orig) in (_submitted(form) if Permission.CATALOG_WRITE in permissions_for(admin.admin.role)
                               else {}).items():
        if draft.state == orig.state:
            continue
        if draft.on and not editor.norm(draft.text):
            drafts[key] = editor.Place()  # только что открытое пустое поле показываем пропуском, а не ошибкой
            continue
        place, problems = editor.clean(draft)
        errors.update({f"{field}:{key[0]}:{key[1]}": message for field, message in problems.items()})
        if place is not None:
            drafts[key] = place
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)

    chat: dict = {}

    async def prepare(db) -> None:
        rows = await editor.load_places(db, [key[0] for key in drafts])
        known = set(await db.scalars(select(Level.id).where(
            Level.id.in_([key[0] for key in drafts]), Level.direction_code == code)))
        for key, place in drafts.items():
            if key[0] not in known:
                continue
            row = rows.get(key)
            if row is None:
                db.add(row := LevelChallenge(level_id=key[0], week=key[1]))
            row.text, row.points = place.text, place.points

    async def arrange(ctx, _view: PreviewView) -> None:
        """Переводит образец на выбранный уровень так, чтобы нынешняя неделя была для него нужной по счёту."""
        current = await latest_week(ctx.session, ctx.user_id)
        assignment = await ctx.session.scalar(select(Assignment).where(
            Assignment.user_id == ctx.user_id, Assignment.direction_code == code, Assignment.status == "active"))
        if assignment is not None:
            assignment.level_id = level_id
            assignment.starts_program_week = current - (week - 1)
            fixed = await ctx.session.scalar(select(DirectionWeek).where(
                DirectionWeek.user_id == ctx.user_id, DirectionWeek.program_week == current,
                DirectionWeek.direction_code == code))
            if fixed is not None:
                fixed.level_key, fixed.level_position = level_key, position
        await ctx.session.flush()
        text, markup = await build_challenges_message(ctx.session, ctx.user_id, current)
        chat["text"] = text
        chat["buttons"] = [button.text for line in markup.inline_keyboard for button in line] if markup else []

    now = get_clock(request).now()
    await session.rollback()  # своё соединение админки не держим, пока строится образец
    screen = (await preview_screens(
        request.app.state.engine, now=now, prepare=prepare, arrange=arrange, views=[PreviewView("home", "home")],
    ))["home"]
    for card in screen.cards:
        for row in getattr(card.view, "rows", ()) if getattr(card.view, "type", None) == "challenges" else ():
            if row.code == code:
                row.expanded = True
    return JSONResponse({"screen": screen.model_dump(mode="json", by_alias=True, exclude_none=True), "chat": chat})
