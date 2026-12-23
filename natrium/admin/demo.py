"""Демо-панель в карточке ученика (этап 06): сценарии из реестра `SCENARIOS` и действие «Следующий день».

Условие доступности — `demo_available`: роутер с префиксом `/users/{user_id}/demo` подключается в `create_app` только при
`settings.demo_mode` (env `DEMO_MODE`), а зависимость-страж всё равно отдаёт 404, если режим выключен или у ученика нет
пометки `is_demo` (пометка ставится в карточке ученика). Панель (`_demo_panel.html`) рисуется только при `demo_available`.

Реестр действий `DEMO_ACTIONS` собирается из `services/demo.SCENARIOS` автоматически (`sync_actions`), поэтому новые
сценарии появляются в панели без правок админки. Действие — `async def action(session, user, now, settings) -> str`
(возвращает текст уведомления). Оно не коммитит: коммит делает роут. `DemoError` показывается как уведомление.
Сценарии — с подтверждением (`confirm`), «Следующий день» — без.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.admin.common import DB, DemoOperator, PageNotFound, check_csrf, get_clock, page_context, templates
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.services.demo import (
    MAX_POINTS, SCENARIOS, DemoError, open_food_diary, parse_points, request_next_day, set_points,
)
from natrium.services.demo.state import panel_state
from natrium.services.rewards import rewards_overview

ActionFn = Callable[[AsyncSession, TelegramUser, datetime, Settings], Awaitable[str]]


@dataclass(frozen=True)
class DemoAction:
    key: str
    title: str
    description: str
    run: ActionFn
    confirm: str | None = None
    expect: str = ""  # что придёт в бот (показывается под кнопкой)


DEMO_ACTIONS: dict[str, DemoAction] = {}


async def _next_day(session: AsyncSession, user: TelegramUser, now: datetime, settings: Settings) -> str:
    return await request_next_day(session, user, now, settings)


def sync_actions() -> dict[str, DemoAction]:
    """Приводит DEMO_ACTIONS в соответствие с реестром сценариев (сценарии, затем «Следующий день» и открытие дневника)."""
    fresh: dict[str, DemoAction] = {}
    for key, sc in SCENARIOS.items():
        fresh[key] = DemoAction(
            key, sc.title, sc.description, sc.prepare,
            confirm=f"Сбросить ученика и подготовить «{sc.title}»? Все его данные будут удалены.", expect=sc.expect)
    fresh["next_day"] = DemoAction(
        "next_day", "Следующий день",
        "Закрывает текущий день по обычным правилам и выдаёт следующий чек-лист при ближайшем тике (до 30 с).",
        _next_day, expect="Текущий день закроется (итог, правка сообщения без кнопок), придёт чек-лист следующего дня; "
                          "в конце недели — итог недели.")
    fresh["food_diary"] = DemoAction(
        "food_diary", "Открыть пищевой дневник",
        "Переводит ученика на уровень «Пищевой дневник» без сброса данных; изменение действует сразу.",
        open_food_diary,
        confirm="Перевести ученика на уровень «Пищевой дневник»? Текущее задание по питанию закроется, "
                "остальной прогресс сохранится.",
        expect="Придёт сообщение «Открылся дневник питания» с меню; строка питания в открытом чек-листе станет "
               "строкой дневника.")
    DEMO_ACTIONS.clear()
    DEMO_ACTIONS.update(fresh)
    return DEMO_ACTIONS


async def panel_context(session: AsyncSession, user: TelegramUser, now: datetime) -> dict:
    """Данные демо-панели для шаблона: список действий и состояние ученика."""
    return {"demo_actions": list(sync_actions().values()), "demo_state": await panel_state(session, user.id, now),
            "demo_max_points": MAX_POINTS}


def demo_available(settings: Settings, user: TelegramUser) -> bool:
    """Демо-панель доступна, только если включён DEMO_MODE и ученик помечен как демо."""
    return bool(settings.demo_mode and user.is_demo)


async def demo_student(request: Request, user_id: int, session: DB, admin: DemoOperator) -> TelegramUser:
    """Ученик для демо-маршрутов; 404, если режим выключен, ученика нет или он не помечен «демо»."""
    user = await session.get(TelegramUser, user_id)
    if user is None or not demo_available(request.app.state.settings, user):
        raise PageNotFound()
    return user


DemoStudent = Annotated[TelegramUser, Depends(demo_student)]

router = APIRouter(prefix="/users/{user_id}/demo")


@router.get("", response_class=HTMLResponse)
async def demo_page(request: Request, user: DemoStudent, session: DB, admin: DemoOperator):
    ctx = await panel_context(session, user, get_clock(request).now())
    return templates.TemplateResponse(
        request, "demo.html", page_context(admin, user=user, actions=ctx["demo_actions"], demo_state=ctx["demo_state"],
                                           notice=None),
    )


@router.get("/points")
async def demo_points(user: DemoStudent, session: DB, admin: DemoOperator) -> dict[str, int | str]:
    """Текущие очки: открытая карточка ученика обновляет показатель без перезагрузки."""
    overview = await rewards_overview(session, user.id)
    await session.commit()  # строка наград создаётся при первом обращении
    return {"points": overview.available_points, "earned": overview.points, "status": overview.status_title}


@router.post("/points")
async def demo_set_points(
    request: Request, user: DemoStudent, session: DB, admin: DemoOperator,
    points: Annotated[str, Form()] = "", csrf_token: Annotated[str, Form()] = "",
):
    check_csrf(admin.csrf_token, csrf_token)
    user_id = user.id
    try:
        await set_points(session, user, parse_points(points), get_clock(request).now(), request.app.state.settings)
    except DemoError as exc:
        await session.rollback()
        return RedirectResponse(f"/users/{user_id}?demo_done={quote(str(exc))}", status_code=303)
    await session.commit()
    return RedirectResponse(f"/users/{user_id}#points", status_code=303)


@router.post("/{action}")
async def demo_run(
    request: Request, action: str, user: DemoStudent, session: DB, admin: DemoOperator,
    csrf_token: Annotated[str, Form()] = "",
):
    check_csrf(admin.csrf_token, csrf_token)
    item = sync_actions().get(action)
    if item is None:
        raise PageNotFound("Такого демо-сценария нет.")
    user_id = user.id  # после rollback объект ученика протухает
    try:
        message = await item.run(session, user, get_clock(request).now(), request.app.state.settings)
    except DemoError as exc:
        await session.rollback()
        message = str(exc)
    else:
        await session.commit()
    return RedirectResponse(f"/users/{user_id}?demo_done={quote(message)}#demo", status_code=303)
