"""Конструктор опроса: вопросы и варианты, порядок, где показывать и живой предпросмотр (static/survey.js).

Вся форма уходит одним JSON-полем `state` — тем же, что принимает services/survey.validate_form.
"""

import json
from dataclasses import asdict, replace
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func, select

from natrium.admin.common import (
    DB, Admin, CatalogWriter, PermissionDenied, check_csrf, get_clock, page_context, preview_available, storable,
    templates,
)
from natrium.models import Survey
from natrium.services import survey as surveys
from natrium.services.admins import Permission, SessionContext, permissions_for, record_change
from natrium.services.catalog_admin import EditConflict, ValidationFailed
from natrium.services.screen_preview import PreviewView, preview_screens

router = APIRouter(prefix="/surveys/questions")

TEXTS_URL = "/catalog/texts?section=survey_chat"
CONFLICT = (
    "Не сохранено: за это время опрос изменили в другом окне. Твой ввод на месте. "
    "«Сохранить» запишет твою версию, «Отменить правки» вернёт сохранённую."
)
STAGE = 1  # этап образца в предпросмотре


async def _reader(admin: Admin) -> SessionContext:
    if not permissions_for(admin.admin.role) & {Permission.CATALOG_READ, Permission.STUDENTS_READ}:
        raise PermissionDenied()
    return admin


Reader = Annotated[SessionContext, Depends(_reader)]


def _state(form: surveys.SurveyForm) -> dict[str, Any]:
    return {
        "enabled": form.enabled, "show_in_app": form.show_in_app,
        "questions": [
            {"id": q.id, "text": q.text,
             "options": [{"id": o.id, "label": o.label, "offers_trainer": o.offers_trainer} for o in q.options]}
            for q in form.questions
        ],
    }


def _parse(raw: str) -> dict[str, Any]:
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        payload = None
    # Без списка вопросов validate_form посчитала бы форму пустой, и сохранение убрало бы весь опрос.
    if not isinstance(payload, dict) or not isinstance(payload.get("questions"), list):
        raise ValidationFailed({"questions": "Обнови страницу: форма устарела."})
    if not storable(payload):
        raise ValidationFailed({"questions": "В тексте есть недопустимые символы."})
    return payload


def _without_gone(payload: dict, form: surveys.SurveyForm) -> dict:
    """После конфликта: то, что в другом окне убрали, повторное сохранение добавит заново."""
    known = {q.id: {o.id for o in q.options} for q in form.questions}
    for question in payload["questions"]:
        options = known.get(question["id"])
        if options is None:
            question["id"], options = None, set()
        for option in question["options"]:
            if option["id"] not in options:
                option["id"] = None
    return payload


async def _page(
    request: Request, session, admin: SessionContext, *, status_code: int = 200, payload: dict | None = None,
    stamp: str | None = None, errors: dict[str, str] | None = None, error: str | None = None,
    notice: str | None = None,
) -> HTMLResponse:
    form = await surveys.load_form(session)
    saved = _state(form)
    open_students = await session.scalar(
        select(func.count(Survey.user_id.distinct())).where(Survey.status == "open"))
    data = {
        "saved": saved, "state": payload or saved, "errors": errors or {},
        "answered": {q.id: q.answered for q in form.questions}, "open": int(open_students or 0),
        "limits": {"questions": surveys.MAX_QUESTIONS, "options_min": surveys.MIN_OPTIONS,
                   "options_max": surveys.MAX_OPTIONS, "text": surveys.MAX_QUESTION_TEXT,
                   "label": surveys.MAX_LABEL},
    }
    return templates.TemplateResponse(
        request, "survey_form.html",
        page_context(
            admin, form=form, stamp=stamp or form.updated_at.isoformat(), data=data, error=error, notice=notice,
            unsaved=bool(error), preview_available=preview_available(request),
            texts_url=TEXTS_URL,
        ),
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
async def questions_page(request: Request, session: DB, admin: Reader, saved: int | None = None):
    notice = None
    if saved is not None:
        notice = "Сохранено." if saved else "Изменений не было."
    return await _page(request, session, admin, notice=notice)


@router.post("", response_class=HTMLResponse)
async def questions_save(request: Request, session: DB, admin: CatalogWriter):
    submitted = await request.form()
    check_csrf(admin.csrf_token, str(submitted.get("csrf_token") or ""))
    stamp = str(submitted.get("updated_at") or "")
    payload = None
    try:
        payload = _parse(str(submitted.get("state") or ""))
        draft = surveys.validate_form(payload)
        try:
            expected = datetime.fromisoformat(stamp)
        except ValueError:
            raise EditConflict() from None
        result = await surveys.save_form(session, draft, expected)
        if result.changed:
            record_change(session, actor_id=admin.admin.id, action="catalog.survey.update", object_key="survey",
                          now=get_clock(request).now())
        await session.commit()
    except ValidationFailed as exc:
        await session.rollback()
        return await _page(request, session, admin, status_code=422, payload=_shaped(payload), stamp=stamp,
                           errors=exc.errors, error="Не сохранено: проверь поля с ошибками.")
    except EditConflict:
        await session.rollback()
        # validate_form уже прошла, поэтому форма данных верная.
        return await _page(request, session, admin, status_code=409,
                           payload=_without_gone(_shaped(payload), await surveys.load_form(session)),
                           error=CONFLICT)
    return RedirectResponse(f"/surveys/questions?saved={int(result.changed)}", status_code=303)


def _shaped(payload: dict | None) -> dict | None:
    """Присланные данные в том виде, который рисует страница: чужие типы и лишние ключи отброшены."""
    if payload is None:
        return None

    def rows(value: object) -> list[dict]:
        return [item if isinstance(item, dict) else {} for item in value] if isinstance(value, list) else []

    def line(value: object) -> str:
        return value if isinstance(value, str) else ""

    def number(value: object) -> int | None:
        return value if type(value) is int else None

    return {
        "enabled": payload.get("enabled") is True, "show_in_app": payload.get("show_in_app") is True,
        "questions": [
            {"id": number(q.get("id")), "text": line(q.get("text")),
             "options": [{"id": number(o.get("id")), "label": line(o.get("label")),
                          "offers_trainer": o.get("offers_trainer") is True} for o in rows(q.get("options"))]}
            for q in rows(payload.get("questions"))
        ],
    }


# ---------------------------------------------------------------- предпросмотр

def _chat(text: str | None, markup) -> dict[str, Any] | None:
    if text is None:
        return None
    rows = markup.inline_keyboard if markup else []
    return {"text": text, "buttons": [button.text for row in rows for button in row]}


@router.post("/preview", response_class=JSONResponse)
async def questions_preview(request: Request, session: DB, admin: Reader):
    """Главная ученика-образца с опросом на выбранном вопросе и на итоге; в базе ничего не остаётся."""
    submitted = await request.form()
    check_csrf(admin.csrf_token, str(submitted.get("csrf_token") or ""))
    try:
        draft = surveys.validate_form(_parse(str(submitted.get("state") or "")))
    except ValidationFailed as exc:
        return JSONResponse({"errors": exc.errors}, status_code=422)
    try:
        selected = max(0, min(int(str(submitted.get("selected") or 0)), len(draft.questions) - 1))
    except ValueError:
        selected = 0
    now, settings = get_clock(request).now(), request.app.state.settings
    chat: dict[str, Any] = {"question": None, "done": None}
    active: dict[str, Any] = {}  # опрос образца и вопросы черновика после записи в базу

    async def prepare(db) -> None:
        current = await surveys.load_form(db)
        await surveys.save_form(db, replace(draft, enabled=True, show_in_app=True), current.updated_at)
        active["questions"] = [asdict(q) for q in (await surveys.load_form(db)).questions]

    async def answer(ctx, question: dict, *, trainer: bool = False):
        options = question["options"]
        option = next((o for o in options if trainer and o["offers_trainer"]), options[0])
        return await surveys.answer_survey(
            ctx.session, ctx.user_id, active["survey"], question["key"], option["key"], now, settings)

    async def arrange(ctx, view: PreviewView) -> None:
        questions = active["questions"]
        if not questions:
            return
        if view.id == "question":
            active["survey"], text, markup = await surveys.first_question(ctx.session, ctx.user_id, STAGE)
            for question in questions[:selected]:
                result = await answer(ctx, question)
                text, markup = result.text, result.reply_markup
            chat["question"] = _chat(text, markup)
        else:
            # Итог со строкой про тренера, если такой вариант есть: так виден весь текст.
            for question in questions[selected:]:
                result = await answer(ctx, question, trainer=True)
            ctx.survey_done = (active["survey"], result.text)
            chat["done"] = _chat(result.text, None)

    await session.rollback()  # своё соединение админки не держим, пока строится образец
    try:
        screens = await preview_screens(
            request.app.state.engine, now=now, prepare=prepare, arrange=arrange,
            views=[PreviewView("question", "home"), PreviewView("done", "home")],
        )
    except ValidationFailed as exc:
        return JSONResponse({"errors": exc.errors}, status_code=422)
    return JSONResponse({
        "screens": {name: screen.model_dump(mode="json", by_alias=True, exclude_none=True) for name, screen in screens.items()},
        "chat": chat,
    })
