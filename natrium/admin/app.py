"""Веб-админка: FastAPI + Jinja2, серверные сессии в PostgreSQL, CSRF-токен на каждой изменяющей форме.

Точка запуска: `natrium-admin` (natrium/admin/main.py). Фабрика create_app принимает зависимости для тестов.
Страницы разнесены по роутерам: ученики (routes_students), каталог (routes_catalog), тексты (routes_texts), демо-панель (demo).
"""

import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.admin import demo, routes_catalog, routes_challenges, routes_editor, routes_materials, routes_students, routes_surveys, routes_texts
from natrium.admin.common import (
    BASE_DIR,
    DB,
    LOGIN_CSRF_COOKIE,
    SESSION_COOKIE,
    Admin,
    BadInput,
    CsrfFailed,
    NotAuthenticated,
    PageNotFound,
    PermissionDenied,
    check_csrf,
    get_clock,
    page_context,
    reject_nul,
    safe_next,
    templates,
)
from natrium.clock import Clock, SystemClock
from natrium.config import Settings, get_settings
from natrium.db import make_engine, make_session_factory
from natrium.services import admins as admin_svc

# ---------------------------------------------------------------- приложение

MINIAPP_DIST = Path("/app/diary_dist")  # та же сборка, что у diary (см. natrium/diary_api.py)
CSP = "default-src 'self'; style-src 'self'; script-src 'self'; form-action 'self'; frame-ancestors 'none'"
# Только сборку предпросмотра можно встроить в кадр своей же админки. data: — шрифты, которые Vite вшивает в CSS.
PREVIEW_CSP = ("default-src 'self'; style-src 'self'; script-src 'self'; font-src 'self' data:; "
               "form-action 'self'; frame-ancestors 'self'")

def create_app(
    settings: Settings | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    clock: Clock | None = None,
    miniapp_dist: Path = MINIAPP_DIST,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = None
        if app.state.session_factory is None:
            engine = make_engine(settings.database_url)
            app.state.session_factory = make_session_factory(engine)
            app.state.engine = engine
        async with app.state.session_factory() as session:
            pwd = settings.bootstrap_admin_password
            await admin_svc.bootstrap_admin(
                session, settings.bootstrap_admin_username, pwd.get_secret_value() if pwd else None
            )
            await session.commit()
        yield
        if engine is not None:
            await engine.dispose()

    app = FastAPI(title="Натриум · админка", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(reject_nul)])
    app.state.settings = settings
    app.state.session_factory = session_factory
    # Предпросмотру на ученике-образце нужно своё соединение с откатываемой транзакцией (services/screen_preview).
    app.state.engine = session_factory.kw["bind"] if session_factory else None
    app.state.clock = clock or SystemClock()
    app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
    app.state.miniapp_dist = miniapp_dist
    preview_assets = miniapp_dist / "assets"
    if preview_assets.is_dir() and not preview_assets.is_symlink():
        app.mount("/miniapp-preview/assets", StaticFiles(directory=preview_assets), name="miniapp-preview-assets")

    tz = ZoneInfo(settings.default_timezone)

    def fmt_dt(value: datetime | None) -> str:
        return value.astimezone(tz).strftime("%d.%m.%Y %H:%M") if value else "—"

    templates.env.filters["dt"] = fmt_dt

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response: Response = await call_next(request)
        preview = request.url.path.startswith("/miniapp-preview/")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN" if preview else "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", PREVIEW_CSP if preview else CSP)
        # Стили и скрипты сверяем по ETag: после обновления админки браузер не должен показывать старые.
        static = request.url.path.startswith("/static")
        response.headers.setdefault("Cache-Control", "no-cache" if static else "no-store")
        return response

    @app.exception_handler(NotAuthenticated)
    async def on_not_authenticated(request: Request, _: NotAuthenticated):
        if request.method in ("GET", "HEAD"):
            target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login?next={quote(target)}", status_code=303)
        return templates.TemplateResponse(
            request, "error.html", {"title": "Нужен вход", "message": "Сессия не найдена или истекла. Войди заново."},
            status_code=401,
        )

    @app.exception_handler(CsrfFailed)
    async def on_csrf(request: Request, _: CsrfFailed):
        return templates.TemplateResponse(
            request, "error.html",
            {"title": "Форма устарела", "message": "Проверка CSRF не пройдена. Обнови страницу и повтори действие."},
            status_code=403,
        )

    @app.exception_handler(PageNotFound)
    async def on_not_found(request: Request, exc: PageNotFound):
        return templates.TemplateResponse(
            request, "error.html", {"title": "Не найдено", "message": exc.message}, status_code=404,
        )

    @app.exception_handler(BadInput)
    async def on_bad_input(request: Request, _: BadInput | None):
        return templates.TemplateResponse(
            request, "error.html",
            {"title": "Неверный запрос", "message": "Неверный параметр в адресе или форме. Вернись назад и повтори."},
            status_code=422,
        )

    @app.exception_handler(RequestValidationError)
    async def on_invalid(request: Request, exc: RequestValidationError):
        # Негодный номер в пути — такого объекта нет; остальное — неверный параметр.
        if any(error["loc"][0] == "path" for error in exc.errors()):
            return await on_not_found(request, PageNotFound())
        return await on_bad_input(request, None)

    @app.exception_handler(PermissionDenied)
    async def on_permission_denied(request: Request, _: PermissionDenied):
        admin = request.state.admin
        return templates.TemplateResponse(
            request, "error.html",
            page_context(admin, title="Доступ запрещён", message="У этой учётной записи нет нужного разрешения."),
            status_code=403,
        )

    def secure_cookie(request: Request) -> bool:
        return settings.admin_cookie_secure or request.url.scheme == "https"

    def set_cookie(request: Request, response: Response, name: str, value: str, max_age: int) -> None:
        response.set_cookie(
            name, value, max_age=max_age, httponly=True, samesite="lax", secure=secure_cookie(request), path="/"
        )

    # ------------------------------------------------------------ маршруты

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @app.get("/")
    async def index(request: Request, session: DB) -> RedirectResponse:
        ctx = await admin_svc.resolve_session(session, request.cookies.get(SESSION_COOKIE), now=get_clock(request).now())
        if ctx is not None:
            permissions = admin_svc.permissions_for(ctx.admin.role)
            for permission, path in (
                (admin_svc.Permission.STUDENTS_READ, "/users"),
                (admin_svc.Permission.CATALOG_READ, "/catalog"),
            ):
                if permission in permissions:
                    return RedirectResponse(path, status_code=303)
        return RedirectResponse("/users", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    async def login_form(request: Request, session: DB, next: str | None = None):
        if await admin_svc.resolve_session(session, request.cookies.get(SESSION_COOKIE), now=get_clock(request).now()):
            return RedirectResponse(safe_next(next), status_code=303)
        token = secrets.token_urlsafe(32)
        response = templates.TemplateResponse(
            request, "login.html", {"csrf_token": token, "next": safe_next(next), "error": None}
        )
        set_cookie(request, response, LOGIN_CSRF_COOKIE, token, max_age=3600)
        return response

    @app.post("/login", response_class=HTMLResponse)
    async def login_submit(
        request: Request,
        session: DB,
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
        csrf_token: Annotated[str, Form()] = "",
        next: Annotated[str, Form()] = "/users",
    ):
        check_csrf(request.cookies.get(LOGIN_CSRF_COOKIE), csrf_token)
        now = get_clock(request).now()
        await admin_svc.prune_login_limits(session, now)
        await session.commit()
        attempt = await admin_svc.try_login(
            session, username, password, peer=request.client.host if request.client else "",
            now=now, max_failures=settings.admin_login_max_failures,
            max_account_failures=settings.admin_login_max_account_failures,
            window=timedelta(seconds=settings.admin_login_window_seconds),
        )
        admin = attempt.admin
        if admin is None:
            await session.commit()
            limited = attempt.retry_after is not None
            token = secrets.token_urlsafe(32)
            response = templates.TemplateResponse(
                request, "login.html",
                {"csrf_token": token, "next": safe_next(next), "username": username,
                 "error": "Слишком много попыток. Попробуй позже." if limited else "Неверный логин или пароль"},
                status_code=429 if limited else 401,
                headers={"Retry-After": str(attempt.retry_after)} if limited else None,
            )
            set_cookie(request, response, LOGIN_CSRF_COOKIE, token, max_age=3600)
            return response
        ttl = timedelta(hours=settings.admin_session_ttl_hours)
        token = await admin_svc.open_session(session, admin, now=get_clock(request).now(), ttl=ttl)
        await session.commit()
        target = safe_next(next)
        if target == "/users" and admin_svc.Permission.STUDENTS_READ not in admin_svc.permissions_for(admin.role):
            target = "/"
        response = RedirectResponse(target, status_code=303)
        set_cookie(request, response, SESSION_COOKIE, token, max_age=int(ttl.total_seconds()))
        response.delete_cookie(LOGIN_CSRF_COOKIE, path="/", secure=secure_cookie(request), httponly=True, samesite="lax")
        return response

    @app.post("/logout")
    async def logout(request: Request, session: DB, admin: Admin, csrf_token: Annotated[str, Form()] = ""):
        check_csrf(admin.csrf_token, csrf_token)
        await admin_svc.close_session(session, request.cookies.get(SESSION_COOKIE))
        await session.commit()
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/", secure=secure_cookie(request), httponly=True, samesite="lax")
        return response

    app.include_router(routes_students.router)
    app.include_router(routes_surveys.router)
    app.include_router(routes_editor.router)
    app.include_router(routes_editor.preview_router)
    app.include_router(routes_texts.router)
    app.include_router(routes_materials.router)
    app.include_router(routes_challenges.router)
    app.include_router(routes_catalog.router)
    if settings.demo_mode:  # демо-слот этапа 06 подключается только при DEMO_MODE
        app.include_router(demo.router)

    return app
