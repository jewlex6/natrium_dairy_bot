"""Страницы учеников: список, карточка, выдача доступа, демо-метка, обзор опросов."""

import secrets
from typing import Annotated
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select

from natrium.admin.common import (
    PAGE_SIZE, DB, AccessWriter, DemoOperator, PageNotFound, StudentsReader, check_csrf, get_clock, page_context,
    templates,
)
from natrium.admin.demo import demo_available, panel_context
from natrium.models import AccessPeriod, TelegramUser, Trainer, TrainerNotification, UserProfile
from natrium.services.access import AccessError, format_access_end
from natrium.services.admin_queries import DEFAULT_CHECKLISTS, student_access_counts, student_card_data, survey_overview
from natrium.services.admin_students import (
    StudentNotFound, grant_student_access, list_students, normalize_access_filter, set_demo_flag,
)
from natrium.services.admins import Permission, permissions_for
from natrium.services.progression_rules import STAGE_TITLES, stage_bounds
from natrium.services.rewards_rules import ACHIEVEMENT_BY_KEY
from natrium.services.survey import OPTIONS, QUESTION_KEYS
from natrium.services.texts import load_texts
from natrium.services.trainers import TrainerError, assign_trainer

router = APIRouter()

ACCESS_TABS = (("all", "Все"), ("active", "Активный"), ("expired", "Истёкший"), ("none", "Без доступа"))
VERB = {"grant": "выдан", "extend": "продлён", "renew": "возобновлён"}
KIND_TITLE = {"grant": "Выдача", "extend": "Продление", "renew": "Возобновление"}
ASSIGNMENT_STATUS = {
    "setup": "настройка", "scheduled": "запланировано", "active": "идёт", "deferred": "отложено",
    "closed": "закрыто", "completed": "завершено",
}
ANSWER_LABEL = {
    "done": "✅ сделано", "not_today": "➖ не сегодня", "postponed": "↪️ перенесено", "failed": "➖ не получилось",
    "missed": "⬜ не отмечено",
}
POINT_REASON = {
    "daily_done": "отметка «сделано»", "weekly_done": "недельное задание", "checklist_filled": "чек-лист заполнен",
    "perfect_day": "идеальный день", "week_goal": "цель недели", "prep_step": "подготовительный шаг",
    "challenge": "мини-челлендж", "checkpoint": "контрольная точка", "comeback": "возвращение", "freeze_purchase": "покупка заморозки",
    "demo_adjust": "изменено в демо-режиме",
}
MODE_TITLE = {"morning_yesterday": "утром — за вчера", "evening_today": "вечером — за сегодня"}
TRAINER_NOTICE = {"set": "Тренер сохранён.", "removed": "Тренер снят."}
SURVEY_KEYS = [f"survey.q.{k}" for k in QUESTION_KEYS] + [
    f"survey.opt.{k}.{o}" for k in QUESTION_KEYS for o in OPTIONS[k]
]


def _survey_answers(labels: dict[str, str], answers: dict[str, str]) -> list[tuple[str, str | None]]:
    """Все вопросы опроса по порядку: (вопрос, подпись ответа или None, если ученик не ответил)."""
    return [
        (labels[f"survey.q.{k}"], labels.get(f"survey.opt.{k}.{answers[k]}") or answers[k] if k in answers else None)
        for k in QUESTION_KEYS
    ]


def _list_query(q: str, access: str, page: int) -> str:
    params = {}
    if q:
        params["q"] = q
    if normalize_access_filter(access) != "all":
        params["access"] = access
    if page > 1:
        params["page"] = page
    return urlencode(params)


def _access_notice(period: AccessPeriod, who: TelegramUser, dup: bool, tz: str) -> str:
    verb = VERB.get(period.kind, "выдан")
    head = "Повторный запрос. Результат исходной операции. " if dup else ""
    starts_at = format_access_end(period.starts_at, tz)
    ends_at = format_access_end(period.ends_at, tz)
    return f"{head}Доступ {verb} на {period.days} дн. для {who.display_name}. Период с {starts_at} до {ends_at}."


@router.get("/users", response_class=HTMLResponse)
async def users_list(
    request: Request, session: DB, admin: StudentsReader, q: str = "", access: str = "all",
    page: Annotated[int, Query(ge=1)] = 1, done: int | None = None, dup: int = 0, error: str | None = None,
):
    now = get_clock(request).now()
    settings = request.app.state.settings
    found = await list_students(session, now, q=q, access=access, page=page, page_size=PAGE_SIZE)
    counts = await student_access_counts(session, now, found.q)
    rows = [
        {"user": r.user, "status": r.access, "trainer": r.trainer_username, "is_trainer": r.is_trainer, "request_key": secrets.token_urlsafe(24), "week": r.week,
         "last_answer_at": r.last_answer_at, "is_demo": r.is_demo, "timezone": r.timezone or settings.default_timezone}
        for r in found.rows
    ]
    notice = None
    if done is not None:
        period = await session.get(AccessPeriod, done)
        who = await session.get(TelegramUser, period.user_id) if period else None
        if period is not None and who is not None:
            profile = await session.get(UserProfile, who.id)
            tz = profile.timezone if profile else settings.default_timezone
            notice = {"user_id": who.id, "text": _access_notice(period, who, bool(dup), tz)}
    return templates.TemplateResponse(
        request, "users.html",
        page_context(
            admin, rows=rows, q=found.q, access=found.access, tabs=ACCESS_TABS, page=found.page, pages=found.pages,
            total=found.total, counts=counts, list_query=_list_query(found.q, found.access, found.page),
            notice=notice, error=error, period_days=settings.access_period_days,
        ),
    )


@router.post("/users/{user_id}/access")
async def grant(
    request: Request, user_id: int, session: DB, admin: AccessWriter,
    csrf_token: Annotated[str, Form()] = "", request_key: Annotated[str, Form()] = "",
    q: Annotated[str, Form()] = "", page: Annotated[int, Form()] = 1, access: Annotated[str, Form()] = "all",
    return_to: Annotated[str, Form()] = "",
):
    check_csrf(admin.csrf_token, csrf_token)
    card = return_to == "card"
    list_query = _list_query(q, access, page)
    if card:
        back = f"/users/{user_id}?" + (list_query + "&" if list_query else "")
    else:
        back = "/users?" + urlencode({"q": q, "access": access, "page": page}) + "&"
    try:
        result = await grant_student_access(
            session, user_id=user_id, request_key=request_key, now=get_clock(request).now(),
            days=request.app.state.settings.access_period_days, admin_id=admin.admin.id,
        )
    except AccessError as exc:
        await session.rollback()
        return RedirectResponse(f"{back}error={quote(str(exc))}", status_code=303)
    await session.commit()
    dup = "" if result.created else "&dup=1"
    anchor = f"#period-{result.period.id}" if card else f"#user-{user_id}"
    return RedirectResponse(f"{back}done={result.period.id}{dup}{anchor}", status_code=303)


@router.post("/users/{user_id}/trainer")
async def set_trainer(
    request: Request, user_id: int, session: DB, admin: AccessWriter, csrf_token: Annotated[str, Form()] = "",
    username: Annotated[str, Form()] = "", remove: Annotated[str, Form()] = "",
    q: Annotated[str, Form()] = "", access: Annotated[str, Form()] = "all", page: Annotated[int, Form()] = 1,
):
    check_csrf(admin.csrf_token, csrf_token)
    if await session.get(TelegramUser, user_id) is None:
        raise PageNotFound("Ученик не найден.")
    list_query = _list_query(q, access, page)
    suffix = f"&{list_query}" if list_query else ""
    try:
        trainer = await assign_trainer(
            session, user_id, "" if remove else username, actor_id=admin.admin.id, now=get_clock(request).now(),
        )
    except TrainerError as exc:
        await session.rollback()
        return RedirectResponse(f"/users/{user_id}?error={quote(str(exc))}{suffix}#trainer", status_code=303)
    await session.commit()
    result = "set" if trainer else "removed"
    return RedirectResponse(f"/users/{user_id}?trainer={result}{suffix}#trainer", status_code=303)


@router.post("/users/{user_id}/demo-flag")
async def demo_flag(
    user_id: int, session: DB, admin: DemoOperator, csrf_token: Annotated[str, Form()] = "",
    value: Annotated[str, Form()] = "0",
    q: Annotated[str, Form()] = "", access: Annotated[str, Form()] = "all", page: Annotated[int, Form()] = 1,
):
    check_csrf(admin.csrf_token, csrf_token)
    flag = value == "1"
    try:
        await set_demo_flag(session, user_id, flag)
    except StudentNotFound:
        await session.rollback()
        raise PageNotFound("Ученик не найден.") from None
    await session.commit()
    list_query = _list_query(q, access, page)
    suffix = f"&{list_query}" if list_query else ""
    return RedirectResponse(f"/users/{user_id}?demo={int(flag)}{suffix}#demo-flag", status_code=303)


@router.get("/users/{user_id}", response_class=HTMLResponse)
async def student_card(
    request: Request, user_id: int, session: DB, admin: StudentsReader,
    cl_page: int = 1, weeks: int = 8,
    done: int | None = None, dup: int = 0, error: str | None = None, demo: int | None = None,
    trainer: str | None = None, demo_done: str | None = None, q: str = "", access: str = "all", page: int = 1,
):
    now = get_clock(request).now()
    settings = request.app.state.settings
    weeks = min(max(weeks, 1), 52)
    cl_page = max(cl_page, 1)
    card = await student_card_data(
        session, user_id, now, weeks=weeks, checklists=DEFAULT_CHECKLISTS,
        checklist_offset=(cl_page - 1) * DEFAULT_CHECKLISTS,
    )
    if card is None:
        raise PageNotFound("Ученик не найден.")
    cl_page = card.checklist_offset // DEFAULT_CHECKLISTS + 1
    cl_pages = max(1, -(-card.checklists_total // DEFAULT_CHECKLISTS))

    ach_keys = [f"ach.{a.key}.title" for a in (ACHIEVEMENT_BY_KEY[a.achievement_key] for a in card.achievements
                                               if a.achievement_key in ACHIEVEMENT_BY_KEY)]
    labels = await load_texts(session, SURVEY_KEYS + ach_keys)
    surveys = [
        {"survey": s.survey, "answers": _survey_answers(labels, s.answers), "answered": len(s.answers)}
        for s in card.surveys
    ]
    own_trainer = await session.get(Trainer, card.user.trainer_id) if card.user.trainer_id else None
    trainer_pending = await session.scalar(
        select(func.count()).select_from(TrainerNotification)
        .where(TrainerNotification.user_id == user_id, TrainerNotification.state == "pending")
    )
    known_trainers = list((await session.scalars(select(Trainer.username).order_by(Trainer.username))).all())
    achievements = [
        {"icon": ACHIEVEMENT_BY_KEY[a.achievement_key].icon, "unlocked_at": a.unlocked_at,
         "title": labels.get(f"ach.{a.achievement_key}.title") or a.achievement_key}
        for a in card.achievements if a.achievement_key in ACHIEVEMENT_BY_KEY
    ]
    notice = None
    access_timezone = card.profile.timezone if card.profile else settings.default_timezone
    if done is not None:
        period = await session.get(AccessPeriod, done)
        if period is not None and period.user_id == user_id:
            notice = _access_notice(period, card.user, bool(dup), access_timezone)
    elif demo is not None:
        notice = "Пометка «демо» поставлена." if demo else "Пометка «демо» снята."
    elif trainer in TRAINER_NOTICE:
        notice = TRAINER_NOTICE[trainer]
    elif demo_done and demo_available(settings, card.user):
        notice = demo_done  # текст из адреса показываем только там, где демо-панель доступна
    show_demo = Permission.DEMO in permissions_for(admin.admin.role) and demo_available(settings, card.user)
    demo_ctx = await panel_context(session, card.user, now) if show_demo else {}
    directions = {d.code: d for d in card.week_directions}
    period_days = settings.access_period_days
    return templates.TemplateResponse(
        request, "user_card.html",
        page_context(
            admin, c=card, u=card.user, notice=notice, error=error, highlight_period=done, period_days=period_days,
            request_key=secrets.token_urlsafe(24), access_timezone=access_timezone, directions=directions,
            weeks=weeks, cl_page=cl_page, q=q, access=normalize_access_filter(access), page=max(page, 1),
            list_query=_list_query(q, access, page), stages=[(n, title, *stage_bounds(n)) for n, title in STAGE_TITLES.items()],
            cl_pages=cl_pages, surveys=surveys, achievements=achievements, assignment_status=ASSIGNMENT_STATUS,
            answer_label=ANSWER_LABEL, point_reason=POINT_REASON, kind_title=KIND_TITLE,
            mode_title=MODE_TITLE, demo_actions=demo_ctx.get("demo_actions", []),
            demo_state=demo_ctx.get("demo_state"), demo_max_points=demo_ctx.get("demo_max_points"),
            show_demo_panel=show_demo,
            trainer=own_trainer, trainer_pending=trainer_pending, known_trainers=known_trainers,
            question_total=len(QUESTION_KEYS),
        ),
    )


@router.get("/surveys", response_class=HTMLResponse)
async def surveys_overview(request: Request, session: DB, admin: StudentsReader, stage: int | None = None):
    rows = await survey_overview(session, stage if stage and stage > 0 else None)
    labels = await load_texts(session, SURVEY_KEYS)
    items = [{"row": r, "answers": _survey_answers(labels, r.answers), "answered": len(r.answers)} for r in rows]
    return templates.TemplateResponse(
        request, "surveys.html",
        page_context(admin, items=items, stage=stage if stage and stage > 0 else None, stage_titles=STAGE_TITLES,
                     question_total=len(QUESTION_KEYS)),
    )
