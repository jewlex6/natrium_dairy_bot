"""Страница «Пользователи»: три вкладки, выдача и снятие доступа, контакт администратора, профиль ученика.

Профиль — отдельный экран `GET /users/{id}` со ссылкой назад на строку человека в списке. Разделы профиля
переключает people.js фрагментами `GET /users/{id}/profile`; без JS те же ссылки открывают экран целиком.
"""

import html
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.admin.common import (
    MAX_ID, PAGE_SIZE, DB, AccessWriter, DemoOperator, PageNotFound, QueryRowId, RowId, StudentsReader, check_csrf,
    get_clock, page_context, templates,
)
from natrium.admin.demo import Dates, demo_available, panel_context
from natrium.models import Checklist, TelegramUser, Trainer, TrainerNotification
from natrium.services.access import AccessError, access_end, access_last_day, get_access_status
from natrium.services.admin_contact import NO_CONTACT, ContactError, get_admin_contact, set_admin_contact
from natrium.services.admin_queries import DEFAULT_CHECKLISTS, DEFAULT_WEEKS, student_card_data, survey_overview
from natrium.services.admin_students import (
    PersonRow, StudentNotFound, list_people, locate_person, normalize_tab, set_demo_flag,
)
from natrium.services.admins import Permission, permissions_for
from natrium.services.app_texts import plural_form
from natrium.services.assignments import weekdays_phrase, wake_window_text
from natrium.services.catalog_admin import DIFFICULTY_TITLES
from natrium.services.habit_screens import DAY_LABELS
from natrium.services.progression_rules import STAGE_TITLES, stage_bounds
from natrium.services.rewards_rules import ACHIEVEMENT_BY_KEY
from natrium.services.schedule import format_time, local_today, parse_time
from natrium.services.students import change_term, make_student, remove_student
from natrium.services.texts import load_texts, render
from natrium.services.trainers import (
    TrainerError, assign_trainer, candidates, confirm_trainer, unassign_trainer, waiting_confirmation,
)

router = APIRouter()

TAB_TITLES = {"users": "Пользователи", "students": "Ученики", "expired": "Истёк доступ"}
EMPTY_TAB = {
    "users": "Здесь появятся люди, которые открыли бота и пока не стали учениками.",
    "students": "Здесь появятся ученики: нажми «Сделать учеником» во вкладке «Пользователи».",
    "expired": "Здесь появятся те, у кого закончился срок доступа, выданный до даты.",
}
SECTIONS = (("weeks", "Недели"), ("tasks", "Задания"), ("checklists", "Чек-листы"), ("points", "Очки"),
            ("surveys", "Опросы"), ("more", "Ещё"), ("demo", "Демо"))
SECTION_ALIASES = {"trainer": "more", "assignments": "tasks", "demo-flag": "more", "access": "more"}
ASSIGNMENT_STATUS = {
    "setup": "ждёт настройки", "scheduled": "запланировано", "active": "идёт", "deferred": "отложено",
    "closed": "закрыто", "completed": "завершено",
}
# Отметка строки чек-листа: класс цвета, значок, подпись.
MARKS = {
    "done": ("done", "✓", "сделано"), "not_today": ("skip", "–", "не сегодня"), "failed": ("skip", "–", "не получилось"),
    "postponed": ("moved", "↷", "перенесено"), "missed": ("none", "×", "не отмечено"),
}
NO_MARK = ("none", "·", "не отмечено")
POINT_REASON = {
    "daily_done": "отметка «сделано»", "weekly_done": "недельное задание", "checklist_filled": "чек-лист заполнен",
    "perfect_day": "идеальный день", "week_goal": "цель недели", "prep_step": "подготовительный шаг",
    "challenge": "мини-челлендж", "checkpoint": "контрольная точка", "comeback": "возвращение",
    "freeze_purchase": "покупка заморозки", "demo_adjust": "изменено в демо-режиме",
}
MODE_TITLE = {"morning_yesterday": "утром — за вчера", "evening_today": "вечером — за сегодня"}
TRAINER_NOTICE = {"set": "Тренер сохранён.", "removed": "Тренер снят.", "confirmed": "Тренер подтверждён."}
PROFILE_NOTICE = {
    "student": "Доступ открыт, бот пришлёт сообщение.", "already": "Доступ уже был открыт, срок не менялся.",
    "term": "Срок доступа изменён.",
}
PROFILE_WINDOWS = (7, 28)  # дней в статистике профиля; окно в 30 дней почти повторяет 28
MAX_TERM_DAYS = 3653
CONTACT_MARK = "\u0000contact\u0000"


def plural(n: int, one: str, few: str, many: str) -> str:
    return (one, few, many)[plural_form(n)]


templates.env.globals["plural"] = plural


# ---------------------------------------------------------------- адреса

def _list_params(q: str, tab: str, page: int) -> dict:
    params = {}
    if normalize_tab(tab) != "users":
        params["tab"] = normalize_tab(tab)
    if q:
        params["q"] = q
    if page > 1:
        params["page"] = page
    return params


def _url(params: dict, anchor: str = "") -> str:
    query = urlencode(params)
    return "/users" + (f"?{query}" if query else "") + (f"#{anchor}" if anchor else "")


def _profile_url(user_id: int, q: str = "", **extra) -> str:
    """Экран профиля; поиск передаётся, чтобы ссылка назад вернула к тому же списку."""
    query = urlencode({**({"q": q} if q else {}), **extra})
    return f"/users/{user_id}" + (f"?{query}" if query else "")


def _section_name(value: str | None) -> str:
    value = SECTION_ALIASES.get(value or "", value or "")
    return value if value in dict(SECTIONS) else "weeks"


# ---------------------------------------------------------------- профиль

def _param_lines(assignment) -> list[str]:
    """Личные параметры уровня человеческими словами: подписи из каталога и то же окно, что в чек-листе."""
    snap, lines = assignment.level_snapshot, []
    labels = {p["key"]: p["label"] for p in snap.get("required_params") or []}
    rules = snap.get("rules") or {}
    for key, raw in (assignment.params or {}).items():
        value = parse_time(raw) if isinstance(raw, str) else None
        if value is None:
            continue
        minutes = rules.get("plan_b_wake_window_minutes" if assignment.plan_b else "wake_window_minutes")
        minutes = minutes or rules.get("wake_window_minutes")
        if key == "wake_window_start" and minutes:
            lines.append(f"Подъём в окне {wake_window_text(value, int(minutes))}")
        elif key in labels:
            lines.append(f"{labels[key]}: {format_time(value)}")
    if assignment.planned_weekdays:
        lines.append(f"Делает {weekdays_phrase(assignment.planned_weekdays)}")
    return lines


def _point_days(rows, dates: Dates) -> list[dict]:
    """Начисления по дням, новые сверху; одинаковые внутри дня свёрнуты в одну запись с числом повторов."""
    def day_of(row):
        return row.report_date or row.created_at.astimezone(dates.tz).date()

    result = []
    for day, items in groupby(sorted(rows, key=lambda p: (day_of(p), p.id), reverse=True), key=day_of):
        parts: dict[str, list[int]] = {}
        for item in items:
            part = parts.setdefault(item.reason, [0, 0])
            part[0] += 1
            part[1] += item.points
        result.append({
            "day": day, "total": sum(points for _, points in parts.values()),
            "parts": [{"title": POINT_REASON.get(reason, reason), "count": count, "points": points}
                      for reason, (count, points) in parts.items()],
        })
    return result


async def _profile(
    request: Request, session: AsyncSession, admin, user_id: int, *, section: str, weeks: int, cl_page: int,
    q: str,
) -> dict | None:
    """Данные профиля; None — у человека нет профиля ученика (не найден, не был учеником или убран)."""
    now = get_clock(request).now()
    settings = request.app.state.settings
    weeks = min(max(weeks, 1), 52)
    access = await get_access_status(session, user_id, now=now)
    if access.state not in ("active", "expired"):
        return None
    card = await student_card_data(
        session, user_id, now, weeks=weeks, checklists=DEFAULT_CHECKLISTS,
        checklist_offset=(max(cl_page, 1) - 1) * DEFAULT_CHECKLISTS, default_timezone=settings.default_timezone,
    )
    if card is None:
        return None
    dates = Dates(now, settings.default_timezone)
    user = card.user
    show_demo = Permission.DEMO in permissions_for(admin.admin.role) and demo_available(settings, user)
    section = _section_name(section)
    if section == "demo" and not show_demo:
        section = "weeks"
    ach_keys = [f"ach.{a.achievement_key}.title" for a in card.achievements if a.achievement_key in ACHIEVEMENT_BY_KEY]
    labels = await load_texts(session, ach_keys)
    demo_ctx = await panel_context(session, user, now) if show_demo else {}

    def link(name: str, **extra) -> str:
        return _profile_url(user.id, q, section=name, **extra)

    stages = [
        {"n": n, "title": title, "start": stage_bounds(n)[0], "end": stage_bounds(n)[1],
         "state": "done" if card.week > stage_bounds(n)[1] else ("current" if card.week >= stage_bounds(n)[0] else "next")}
        for n, title in STAGE_TITLES.items()
    ]
    point_days = _point_days(card.points_recent, dates)
    windows = [window for window in card.stats.windows if window.size in PROFILE_WINDOWS]
    has_stats = any(window.valid_days for window in windows)
    trainer = await session.get(Trainer, user.trainer_id) if user.trainer_id else None
    return {
        "c": card, "u": user, "dates": dates, "section": section, "link": link, "q": q,
        "sections": [(code, title) for code, title in SECTIONS if code != "demo" or show_demo],
        "weeks": weeks, "cl_page": card.checklist_offset // DEFAULT_CHECKLISTS + 1,
        "cl_pages": max(1, -(-card.checklists_total // DEFAULT_CHECKLISTS)),
        "stages": stages, "difficulties": DIFFICULTY_TITLES, "day_labels": DAY_LABELS,
        "status_titles": ASSIGNMENT_STATUS, "marks": MARKS, "no_mark": NO_MARK,
        "point_days": point_days, "mode_titles": MODE_TITLE, "param_lines": _param_lines,
        "workout_types": card.workout_types,
        "directions_by_code": {d.code: d for d in card.week_directions},
        "achievements": [
            {"icon": ACHIEVEMENT_BY_KEY[a.achievement_key].icon, "unlocked_at": a.unlocked_at,
             "title": labels.get(f"ach.{a.achievement_key}.title") or a.achievement_key}
            for a in card.achievements if a.achievement_key in ACHIEVEMENT_BY_KEY
        ],
        "trainer": trainer,
        "trainer_candidates": await candidates(session, trainer) if trainer else [],
        "trainer_person": await session.scalar(
            select(TelegramUser).where(TelegramUser.telegram_id == trainer.telegram_id)
        ) if trainer and trainer.telegram_id else None,
        "trainer_pending": await session.scalar(
            select(func.count()).select_from(TrainerNotification)
            .where(TrainerNotification.user_id == user_id, TrainerNotification.state == "pending")),
        "known_trainers": list((await session.scalars(select(Trainer.username).order_by(Trainer.username))).all()),
        "demo_mode": settings.demo_mode, "show_demo_panel": show_demo, "demo_actions": demo_ctx.get("demo_actions", []),
        "demo_state": demo_ctx.get("demo_state"), "demo_max_points": demo_ctx.get("demo_max_points"),
        "term_url": _profile_url(user.id, q, form=user.id),
        "access_day": access_last_day(access.ends_at, settings.default_timezone) if access.ends_at else None,
        "has_progress": card.checklists_total > 0,
        "paused": access.state == "expired",
        "not_set_up": bool(card.directions) and all(d.state == "not_onboarded" for d in card.directions),
        "has_stats": has_stats, "windows": windows,
        # пока нет ни одного закрытого дня, недели без заданий не показываются
        "shown_weeks": [w for w in card.weekly_results if has_stats or any(w.cells)],
    }


# ---------------------------------------------------------------- список

async def _dialog(request: Request, session: AsyncSession, user_id: int) -> dict | None:
    """Окно «Сделать учеником» / «Изменить срок», открытое с сервера (без JS или после ошибки)."""
    user = await session.get(TelegramUser, user_id)
    if user is None:
        return None
    access = await get_access_status(session, user_id, now=get_clock(request).now())
    active = access.state == "active"
    tz = request.app.state.settings.default_timezone
    started = await session.scalar(select(Checklist.id).where(Checklist.user_id == user_id).limit(1))
    return {
        "user_id": user.id, "name": user.display_name, "active": active,
        "until": access_last_day(access.ends_at, tz).isoformat() if active and access.ends_at else "",
        "progress": started is not None and not active,
    }


async def _render(
    request: Request, session: AsyncSession, admin, *, tab: str, q: str, page: int, form: int | None = None,
    done: str | None = None, who: int | None = None, error: str | None = None, demo_done: str | None = None,
    contact_value: str | None = None, contact_error: str | None = None, status_code: int = 200,
):
    now = get_clock(request).now()
    settings = request.app.state.settings
    found = await list_people(session, now, q=q, tab=tab, page=page, page_size=PAGE_SIZE)
    dates = Dates(now, settings.default_timezone)
    params = _list_params(found.q, found.tab, found.page)

    def tab_url(name: str) -> str:
        return _url(_list_params(found.q, name, 1))

    def page_url(number: int) -> str:
        return _url(_list_params(found.q, found.tab, number))

    def profile_url(user_id: int) -> str:
        return _profile_url(user_id, found.q)

    def form_url(user_id: int) -> str:
        return _url({**params, "form": user_id})

    def term_date(row: PersonRow) -> str:
        return dates.day(access_last_day(row.ends_at, settings.default_timezone), year=True) if row.ends_at else ""

    notice = None
    if done == "contact":
        notice = {"text": "Контакт сохранён.", "href": None}
    elif done and who is not None and (user := await session.get(TelegramUser, who)) is not None:
        text, link_text = {
            "student": ("теперь ученик", "Открыть профиль"),
            "already": ("уже ученик, срок не менялся", "Открыть профиль"),
            "term": ("— срок доступа изменён", "Открыть профиль"),
            "removed": ("больше не ученик, прогресс сохранён", "Показать в «Пользователях»"),
            "gone": ("и так не ученик", "Показать в списке"),
        }.get(done, (None, None))
        if text:
            notice = {"text": f"{user.display_name} {text}.", "href": f"/users/{user.id}", "link": link_text}
    elif demo_done and who is not None:
        user = await session.get(TelegramUser, who)
        if user is not None and demo_available(settings, user):  # текст из адреса — только где есть демо-панель
            notice = {"text": demo_done, "href": None}
    contact = await get_admin_contact(session)
    # Пример фразы бота: тот же текст, что получает человек без доступа; место контакта подставляет страница.
    sample = (await load_texts(session, ["access.none"]))["access.none"]
    before, found_mark, after = render(
        sample, contact=CONTACT_MARK, ends_on="", raw={"contact_line": f"\nНапиши {CONTACT_MARK}."},
    ).partition(CONTACT_MARK)
    fallback = settings.support_contact or NO_CONTACT
    return templates.TemplateResponse(
        request, "users.html",
        page_context(
            admin, demo_links=Permission.DEMO in permissions_for(admin.admin.role) and settings.demo_mode,
            found=found, q=found.q, tab=found.tab, page=found.page, tab_titles=TAB_TITLES,
            empty_text=EMPTY_TAB[found.tab], tab_url=tab_url, page_url=page_url, profile_url=profile_url, form_url=form_url,
            term_date=term_date, notice=notice, error=error,
            contact=contact, contact_value=contact_value if contact_value is not None else (f"@{contact}" if contact else ""),
            contact_error=contact_error, sample_before=html.unescape(before), sample_after=html.unescape(after),
            waiting_trainers=await waiting_confirmation(session),
            sample_has_contact=bool(found_mark), contact_fallback=fallback,
            dialog=await _dialog(request, session, form) if form is not None else None, cancel_url=page_url(found.page),
            today_iso=local_today(now, settings.default_timezone).isoformat(),
        ),
        status_code=status_code,
    )


@router.get("/users", response_class=HTMLResponse)
async def users_list(
    request: Request, session: DB, admin: StudentsReader, q: str = "", tab: str = "users",
    page: Annotated[int, Query(ge=1)] = 1, form: QueryRowId = None, done: str | None = None, who: QueryRowId = None,
    error: str | None = None, demo_done: str | None = None,
):
    return await _render(
        request, session, admin, tab=tab, q=q, page=page, form=form, done=done, who=who, error=error,
        demo_done=demo_done,
    )


@router.post("/users/contact")
async def save_contact(
    request: Request, session: DB, admin: AccessWriter, csrf_token: Annotated[str, Form()] = "",
    contact: Annotated[str, Form()] = "", q: Annotated[str, Form()] = "", tab: Annotated[str, Form()] = "users",
    page: Annotated[int, Form()] = 1,
):
    check_csrf(admin.csrf_token, csrf_token)
    try:
        await set_admin_contact(session, contact, actor_id=admin.admin.id, now=get_clock(request).now())
    except ContactError as exc:
        await session.rollback()
        return await _render(
            request, session, admin, tab=tab, q=q, page=page, contact_value=contact, contact_error=str(exc),
            status_code=422,
        )
    await session.commit()
    return RedirectResponse(_url({**_list_params(q, tab, page), "done": "contact"}), status_code=303)


# ---------------------------------------------------------------- доступ

def _term(request: Request, mode: str, until: str) -> datetime | None:
    """Конец доступа из формы: None — бессрочно. AccessError — текст для администратора."""
    if mode == "forever":
        return None
    tz = request.app.state.settings.default_timezone
    today = local_today(get_clock(request).now(), tz)
    try:
        if mode != "date":
            raise ValueError
        last_day = date.fromisoformat(until)
    except ValueError:
        raise AccessError("Укажи дату, до которой открыт доступ.") from None
    if last_day < today:
        raise AccessError("Эта дата уже прошла: выбери сегодня или позже.")
    if last_day > today + timedelta(days=MAX_TERM_DAYS):
        raise AccessError("Слишком далёкая дата. Для доступа без срока выбери «Бессрочно».")
    return access_end(last_day, tz)


def _back(q: str, tab: str, page: int, **extra) -> RedirectResponse:
    return RedirectResponse(_url({**_list_params(q, tab, page), **extra}), status_code=303)


async def _access_action(request: Request, session: AsyncSession, admin, user_id: int, action, *, mode, until, state):
    """Общее для «сделать учеником» и «изменить срок»: разбор срока, действие, возврат туда, откуда нажали."""
    q, tab, page, from_profile = state

    def back(**extra) -> RedirectResponse:
        if from_profile:
            return RedirectResponse(_profile_url(user_id, q, **extra), status_code=303)
        return _back(q, tab, page, **extra)

    if await session.get(TelegramUser, user_id) is None:
        raise PageNotFound("Пользователь не найден.")
    try:
        ends_at = _term(request, mode, until)
        done = await action(ends_at)
    except AccessError as exc:
        await session.rollback()
        return back(form=user_id, error=str(exc))
    await session.commit()
    return back(done=done, **({} if from_profile else {"who": user_id}))


@router.post("/users/{user_id}/student")
async def set_student(
    request: Request, user_id: RowId, session: DB, admin: AccessWriter, csrf_token: Annotated[str, Form()] = "",
    mode: Annotated[str, Form()] = "forever", until: Annotated[str, Form()] = "", q: Annotated[str, Form()] = "",
    tab: Annotated[str, Form()] = "users", page: Annotated[int, Form()] = 1,
    from_profile: Annotated[bool, Form()] = False,
):
    check_csrf(admin.csrf_token, csrf_token)

    async def action(ends_at):
        created = await make_student(
            session, user_id, now=get_clock(request).now(), ends_at=ends_at, admin_id=admin.admin.id,
            settings=request.app.state.settings,
        )
        return "student" if created else "already"

    return await _access_action(
        request, session, admin, user_id, action, mode=mode, until=until, state=(q, tab, page, from_profile))


@router.post("/users/{user_id}/term")
async def set_term(
    request: Request, user_id: RowId, session: DB, admin: AccessWriter, csrf_token: Annotated[str, Form()] = "",
    mode: Annotated[str, Form()] = "forever", until: Annotated[str, Form()] = "", q: Annotated[str, Form()] = "",
    tab: Annotated[str, Form()] = "students", page: Annotated[int, Form()] = 1,
    from_profile: Annotated[bool, Form()] = False,
):
    check_csrf(admin.csrf_token, csrf_token)

    async def action(ends_at):
        await change_term(
            session, user_id, now=get_clock(request).now(), ends_at=ends_at, admin_id=admin.admin.id,
            settings=request.app.state.settings,
        )
        return "term"

    return await _access_action(
        request, session, admin, user_id, action, mode=mode, until=until, state=(q, tab, page, from_profile))


@router.post("/users/{user_id}/remove")
async def unset_student(
    request: Request, user_id: RowId, session: DB, admin: AccessWriter, csrf_token: Annotated[str, Form()] = "",
    q: Annotated[str, Form()] = "", tab: Annotated[str, Form()] = "students", page: Annotated[int, Form()] = 1,
):
    check_csrf(admin.csrf_token, csrf_token)
    if await session.get(TelegramUser, user_id) is None:
        raise PageNotFound("Пользователь не найден.")
    try:
        removed = await remove_student(
            session, user_id, now=get_clock(request).now(), admin_id=admin.admin.id,
            settings=request.app.state.settings,
        )
    except AccessError as exc:
        await session.rollback()
        return _back(q, tab, page, error=str(exc))
    await session.commit()
    return _back(q, tab, page, done="removed" if removed else "gone", who=user_id)


# ---------------------------------------------------------------- тренер и демо-метка

@router.post("/users/{user_id}/trainer")
async def set_trainer(
    request: Request, user_id: RowId, session: DB, admin: AccessWriter, csrf_token: Annotated[str, Form()] = "",
    username: Annotated[str, Form()] = "", remove: Annotated[str, Form()] = "",
    q: Annotated[str, Form()] = "",
):
    check_csrf(admin.csrf_token, csrf_token)
    if await session.get(TelegramUser, user_id) is None:
        raise PageNotFound("Ученик не найден.")
    suffix = f"&{urlencode({'q': q})}" if q else ""
    change = {"actor_id": admin.admin.id, "now": get_clock(request).now()}
    try:
        if remove:
            trainer = await unassign_trainer(session, user_id, **change)
        else:
            trainer = await assign_trainer(session, user_id, username, **change)
    except TrainerError as exc:
        await session.rollback()
        return RedirectResponse(
            f"/users/{user_id}?{urlencode({'error': str(exc), 'section': 'more'})}{suffix}#section", status_code=303)
    await session.commit()
    result = "set" if trainer else "removed"
    return RedirectResponse(f"/users/{user_id}?trainer={result}{suffix}#section", status_code=303)


@router.post("/users/{user_id}/demo-flag")
async def demo_flag(
    request: Request, user_id: RowId, session: DB, admin: DemoOperator, csrf_token: Annotated[str, Form()] = "",
    value: Annotated[str, Form()] = "0", q: Annotated[str, Form()] = "",
):
    check_csrf(admin.csrf_token, csrf_token)
    # С пометкой в рабочей базе не запустятся ни бот, ни Mini App, ни админка (runtime_guard).
    if not request.app.state.settings.demo_mode:
        raise PageNotFound()
    flag = value == "1"
    try:
        await set_demo_flag(session, user_id, flag)
    except StudentNotFound:
        await session.rollback()
        raise PageNotFound("Ученик не найден.") from None
    await session.commit()
    suffix = f"&{urlencode({'q': q})}" if q else ""
    return RedirectResponse(f"/users/{user_id}?demo={int(flag)}{suffix}#section", status_code=303)


@router.post("/users/{user_id}/trainer/confirm")
async def confirm_student_trainer(
    request: Request, user_id: RowId, session: DB, admin: AccessWriter, csrf_token: Annotated[str, Form()] = "",
    telegram_id: Annotated[int, Form(ge=0, le=MAX_ID)] = 0, q: Annotated[str, Form()] = "",
):
    check_csrf(admin.csrf_token, csrf_token)
    if await session.get(TelegramUser, user_id) is None:
        raise PageNotFound("Ученик не найден.")
    suffix = f"&{urlencode({'q': q})}" if q else ""
    try:
        await confirm_trainer(session, user_id, telegram_id, actor_id=admin.admin.id, now=get_clock(request).now())
    except TrainerError as exc:
        await session.rollback()
        return RedirectResponse(
            f"/users/{user_id}?{urlencode({'error': str(exc), 'section': 'more'})}{suffix}#section", status_code=303)
    await session.commit()
    return RedirectResponse(f"/users/{user_id}?trainer=confirmed{suffix}#section", status_code=303)


# ---------------------------------------------------------------- экран профиля

@router.get("/users/{user_id}", response_class=HTMLResponse)
async def person_page(
    request: Request, user_id: RowId, session: DB, admin: StudentsReader, q: str = "", section: str | None = None,
    weeks: int = DEFAULT_WEEKS, cl_page: int = 1, form: int | None = None, done: str | None = None,
    error: str | None = None, demo_done: str | None = None, trainer: str | None = None, demo: int | None = None,
):
    """Профиль ученика отдельным экраном. У кого профиля нет — его строка во вкладке «Пользователи»."""
    found = await locate_person(session, get_clock(request).now(), user_id, q=q, page_size=PAGE_SIZE)
    if found is None:
        raise PageNotFound("Пользователь не найден.")
    tab, page, query = found
    back = _list_params(query, tab, page)
    if not section:
        section = "demo" if demo_done else ("more" if trainer or demo is not None else None)
    profile = await _profile(request, session, admin, user_id, section=section, weeks=weeks, cl_page=cl_page, q=query)
    if profile is None:
        passed = {"error": error} if error else ({"demo_done": demo_done, "who": user_id} if demo_done else {})
        return RedirectResponse(_url({**back, **passed}, f"user-{user_id}"), status_code=303)
    settings = request.app.state.settings
    notice = PROFILE_NOTICE.get(done) or TRAINER_NOTICE.get(trainer)
    if demo is not None:
        notice = "Пометка «демо» поставлена." if demo else "Пометка «демо» снята."
    elif demo_done and demo_available(settings, profile["u"]):
        notice = demo_done  # текст из адреса показываем только там, где демо-панель доступна
    return templates.TemplateResponse(
        request, "profile.html",
        page_context(
            admin, **profile, tab=tab, page=page, tab_titles=TAB_TITLES, back_url=_url(back, f"user-{user_id}"),
            is_trainer=await session.scalar(
                select(Trainer.id).where(Trainer.telegram_id == profile["u"].telegram_id).limit(1)) is not None,
            notice=notice, error=error,
            # итог действия внутри раздела стоит под вкладками: туда прокручивает адрес `#section`
            note_in_section=bool(error or trainer or demo_done or demo is not None),
            dialog=await _dialog(request, session, user_id) if form is not None else None,
            from_profile=True, cancel_url=profile["link"](profile["section"]),
            today_iso=local_today(get_clock(request).now(), settings.default_timezone).isoformat(),
        ),
    )


@router.get("/users/{user_id}/profile", response_class=HTMLResponse)
async def profile_section(
    request: Request, user_id: RowId, session: DB, admin: StudentsReader, section: str | None = None,
    weeks: int = DEFAULT_WEEKS, cl_page: int = 1, q: str = "",
):
    """Один раздел профиля для подмены на месте."""
    profile = await _profile(
        request, session, admin, user_id, section=section, weeks=weeks, cl_page=cl_page, q=q.strip())
    if profile is None:
        raise PageNotFound("Профиля ученика нет.")
    return templates.TemplateResponse(request, "_profile_section.html", page_context(admin, **profile))


@router.get("/surveys", response_class=HTMLResponse)
async def surveys_overview(
    request: Request, session: DB, admin: StudentsReader,
    stage: Annotated[int | None, Query(le=32767)] = None,  # surveys.stage — SMALLINT
):
    rows = await survey_overview(session, stage if stage and stage > 0 else None)
    return templates.TemplateResponse(
        request, "surveys.html",
        page_context(admin, items=rows, stage=stage if stage and stage > 0 else None, stage_titles=STAGE_TITLES),
    )
