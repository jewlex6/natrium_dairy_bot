"""Общее для страниц админки: шаблоны, сессия БД, вход, CSRF."""

import hmac
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Path as PathParam, Query, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.clock import Clock
from natrium.services import admins as admin_svc

BASE_DIR = Path(__file__).resolve().parent
SESSION_COOKIE = "natrium_admin"
LOGIN_CSRF_COOKIE = "natrium_login_csrf"
PAGE_SIZE = 50
PREVIEW_PAGE = "preview.html"  # сборка Mini App для телефона в админке
MAX_ID = 2**63 - 1  # BIGINT: число больше до базы не донести
# Номера из адреса; levels.id — INTEGER.
RowId = Annotated[int, PathParam(ge=1, le=MAX_ID)]
LevelId = Annotated[int, PathParam(ge=1, le=2**31 - 1)]
QueryRowId = Annotated[int | None, Query(ge=-MAX_ID, le=MAX_ID)]

templates = Jinja2Templates(directory=BASE_DIR / "templates")


class NotAuthenticated(Exception):
    pass


class CsrfFailed(Exception):
    pass


class PermissionDenied(Exception):
    pass


class BadInput(Exception):
    pass


async def reject_nul(request: Request) -> None:
    """PostgreSQL не принимает NUL в тексте; зависимость всего приложения, поэтому действует и на новые маршруты."""
    pairs = [*request.path_params.items(), *request.query_params.multi_items()]
    if request.method == "POST":
        pairs += (await request.form()).multi_items()
    if any(isinstance(part, str) and "\0" in part for pair in pairs for part in pair):
        raise BadInput()


def storable(value: object) -> bool:
    """Примет ли база строки разобранного JSON: без NUL и одиночных суррогатов."""
    rest = [value]
    while rest:
        item = rest.pop()
        if isinstance(item, str):
            if any(char == "\0" or "\ud800" <= char <= "\udfff" for char in item):
                return False
        elif isinstance(item, dict):
            rest += [*item.keys(), *item.values()]
        elif isinstance(item, list):
            rest += item
    return True


# ---------------------------------------------------------------- зависимости

async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


DB = Annotated[AsyncSession, Depends(get_db)]


def get_clock(request: Request) -> Clock:
    return request.app.state.clock


async def current_admin(request: Request, session: DB) -> admin_svc.SessionContext:
    ctx = await admin_svc.resolve_session(session, request.cookies.get(SESSION_COOKIE), now=get_clock(request).now())
    if ctx is None:
        raise NotAuthenticated()
    session.expunge(ctx.admin)  # rollback в обработчике не должен «протухать» админа, нужного шапке страницы
    request.state.admin = ctx
    return ctx


Admin = Annotated[admin_svc.SessionContext, Depends(current_admin)]


def require_permission(permission: admin_svc.Permission):
    async def authorized(admin: Admin) -> admin_svc.SessionContext:
        if permission not in admin_svc.permissions_for(admin.admin.role):
            raise PermissionDenied()
        return admin

    return authorized


StudentsReader = Annotated[admin_svc.SessionContext, Depends(require_permission(admin_svc.Permission.STUDENTS_READ))]
AccessWriter = Annotated[admin_svc.SessionContext, Depends(require_permission(admin_svc.Permission.ACCESS_WRITE))]
CatalogReader = Annotated[admin_svc.SessionContext, Depends(require_permission(admin_svc.Permission.CATALOG_READ))]
CatalogWriter = Annotated[admin_svc.SessionContext, Depends(require_permission(admin_svc.Permission.CATALOG_WRITE))]
DemoOperator = Annotated[admin_svc.SessionContext, Depends(require_permission(admin_svc.Permission.DEMO))]


def check_csrf(expected: str | None, submitted: str | None) -> None:
    if not expected or not submitted or not hmac.compare_digest(expected.encode(), submitted.encode()):
        raise CsrfFailed()


def safe_next(target: str | None) -> str:
    if (target and target.startswith("/") and not target.startswith("//") and "\\" not in target
            and not any(ord(char) < 32 or ord(char) == 127 for char in target)):
        return target
    return "/users"




def page_context(admin: admin_svc.SessionContext, **extra) -> dict:
    """Контекст страницы: шапка (имя админа, CSRF-токен для выхода и форм) + данные страницы."""
    return {"admin": admin.admin, "csrf_token": admin.csrf_token,
            "permissions": admin_svc.permissions_for(admin.admin.role), **extra}


class PageNotFound(Exception):
    def __init__(self, message: str = "Такой страницы нет.") -> None:
        super().__init__(message)
        self.message = message


def preview_available(request: Request) -> bool:
    file = request.app.state.miniapp_dist / PREVIEW_PAGE
    return file.is_file() and not file.is_symlink()
