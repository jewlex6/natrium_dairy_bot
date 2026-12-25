"""Общее для страниц админки: шаблоны, сессия БД, вход, CSRF."""

import hmac
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.clock import Clock
from natrium.services import admins as admin_svc

BASE_DIR = Path(__file__).resolve().parent
SESSION_COOKIE = "natrium_admin"
LOGIN_CSRF_COOKIE = "natrium_login_csrf"
PAGE_SIZE = 50
PREVIEW_PAGE = "preview.html"  # сборка Mini App для телефона в админке

templates = Jinja2Templates(directory=BASE_DIR / "templates")


class NotAuthenticated(Exception):
    pass


class CsrfFailed(Exception):
    pass


class PermissionDenied(Exception):
    pass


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
