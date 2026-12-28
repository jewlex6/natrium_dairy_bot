"""HTTP-приложение привычек для Telegram Mini App."""

import hashlib
import hmac
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qsl

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect
from starlette.staticfiles import StaticFiles

from natrium.bot.checklist_message import redraw_checklist
from natrium.bot.client import make_bot
from natrium.bot.telegram_io import edit_text
from natrium.clock import SystemClock
from natrium.config import Settings, get_settings
from natrium.db import make_engine, make_session_factory
from natrium.models import TelegramUser, UserProfile
from natrium.runtime_guard import ServiceNotReady, assert_service_ready, explain_not_ready
from natrium.runtime_logging import describe_error, protect_runtime_logs
from natrium.services.access import get_access_status
from natrium.services import food_journal
from natrium.services.app_texts import Labels, load_labels
from natrium.services.assignments import AssignmentError
from natrium.services.habit_actions import HabitAction, HabitContext, HabitError, Screen, STALE
from natrium.services.habit_screens import habit_screen
from natrium.services.survey import chat_update
from natrium.services.users import get_profile, lock_telegram_user

INIT_DATA_MAX_AGE = 3600
# Часы diary могут отставать от Telegram: измеренное расхождение составило 36 секунд.
INIT_DATA_FUTURE_SKEW = 120
JSON_BODY_LIMIT = 4096
PHOTO_LIMIT = 10 * 1024 * 1024
# Подписи для экранов, которые клиент рисует до первого ответа (нет сети, сессия истекла, доступ на паузе).
TEXTS_SLOT = '<script type="application/json" id="natrium-texts">{}</script>'
DIST = Path("/app/diary_dist")
log = logging.getLogger(__name__)


def telegram_auth_from_header(header: str, token: str, now: datetime) -> tuple[int, int]:
    scheme, _, data = header.partition(" ")
    if scheme.lower() != "tma" or not 0 < len(data) <= 16_384:
        raise ValueError
    pairs = parse_qsl(data, strict_parsing=True, errors="strict", max_num_fields=32)
    fields = dict(pairs)
    if len(fields) != len(pairs) or any(
        not re.fullmatch(r"[a-zA-Z0-9_]+", key) or "\n" in value or "\r" in value
        for key, value in pairs
    ):
        raise ValueError
    received = fields.pop("hash", "")
    if not re.fullmatch(r"[0-9a-f]{64}", received):
        raise ValueError
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.digest(b"WebAppData", token.encode(), hashlib.sha256)
    expected = hmac.digest(secret, check.encode(), hashlib.sha256).hex()
    if not hmac.compare_digest(expected, received):
        raise ValueError

    timestamp = fields.get("auth_date", "")
    if not re.fullmatch(r"[0-9]{1,12}", timestamp):
        raise ValueError
    auth_date = int(timestamp)
    age = now.timestamp() - auth_date
    if not -INIT_DATA_FUTURE_SKEW <= age <= INIT_DATA_MAX_AGE:
        raise ValueError
    user = json.loads(fields.get("user", "null"))
    user_id = user.get("id") if isinstance(user, dict) else None
    if type(user_id) is not int or not 0 < user_id < 2**63:
        raise ValueError
    return user_id, auth_date


@asynccontextmanager
async def lifespan(app: FastAPI):
    protect_runtime_logs()
    try:
        app.state.settings = get_settings()
        engine = make_engine(app.state.settings.database_url, hide_parameters=True)
    except Exception as error:
        log.error("Сбой конфигурации Mini App: %s", describe_error(error))
        raise ServiceNotReady("Сбой конфигурации Mini App") from None
    app.state.clock = SystemClock()
    try:
        await assert_service_ready(engine)
        app.state.sessions = make_session_factory(engine)
        yield
    except ServiceNotReady as error:
        log.error("%s", explain_not_ready(error))
        raise
    except Exception as error:
        log.error("Сбой запуска или работы Mini App: %s", describe_error(error))
        raise
    finally:
        await engine.dispose()


@dataclass(frozen=True)
class DiaryRequest:
    session: AsyncSession
    user_id: int
    settings: Settings
    auth_date: int
    revoked_at: datetime | None
    session_key: str


def check_diary_session(revoked_at: datetime | None, auth_date: int) -> None:
    if revoked_at is not None and auth_date <= revoked_at.timestamp():
        raise HTTPException(401, "Откройте приложение заново из Telegram")


async def lock_diary_session(ctx: DiaryRequest) -> UserProfile:
    # Строка пользователя сохраняется при сбросе, профиль читается после взятия блокировки.
    user = await lock_telegram_user(ctx.session, ctx.user_id)
    if user is None:
        raise HTTPException(403, "Доступ к Натриуму закрыт")
    profile = await get_profile(ctx.session, ctx.user_id, lock=True)
    revoked_at = profile.diary_sessions_revoked_at if profile is not None else None
    if revoked_at != ctx.revoked_at:
        raise HTTPException(401, "Откройте приложение заново из Telegram")
    check_diary_session(revoked_at, ctx.auth_date)
    if profile is None:
        raise HTTPException(403, "Доступ к Натриуму закрыт")
    return profile


async def require_diary_access(session: AsyncSession, user_id: int, now: datetime) -> None:
    if not (await get_access_status(session, user_id, now=now)).is_active:
        raise HTTPException(403, "Доступ к Натриуму закрыт")


async def check_locked_diary(request: Request, ctx: DiaryRequest) -> datetime:
    # Запрос мог ждать блокировку до истечения сессии.
    now = request.app.state.clock.now()
    if not -INIT_DATA_FUTURE_SKEW <= now.timestamp() - ctx.auth_date <= INIT_DATA_MAX_AGE:
        raise HTTPException(401, "Откройте приложение заново из Telegram")
    await require_diary_access(ctx.session, ctx.user_id, now)
    return now


async def authorized(request: Request) -> AsyncIterator[DiaryRequest]:
    settings: Settings = request.app.state.settings
    if settings.bot_token is None or not settings.bot_token.get_secret_value():
        raise HTTPException(503, "Приложение временно недоступно")
    now = request.app.state.clock.now()
    headers = request.headers.getlist("authorization")
    try:
        if len(headers) != 1:
            raise ValueError
        telegram_id, auth_date = telegram_auth_from_header(headers[0], settings.bot_token.get_secret_value(), now)
    except (ValueError, RecursionError):
        raise HTTPException(401, "Откройте приложение заново из Telegram") from None
    async with request.app.state.sessions() as session:
        user_id = await session.scalar(select(TelegramUser.id).where(TelegramUser.telegram_id == telegram_id))
        if user_id is None:
            raise HTTPException(403, "Доступ к Натриуму закрыт")
        profile = await get_profile(session, user_id)
        revoked_at = profile.diary_sessions_revoked_at if profile is not None else None
        check_diary_session(revoked_at, auth_date)
        await require_diary_access(session, user_id, now)
        await session.rollback()
        session_key = hashlib.sha256(headers[0].encode()).hexdigest()
        yield DiaryRequest(session, user_id, settings, auth_date, revoked_at, session_key)


Authorized = Annotated[DiaryRequest, Depends(authorized)]


async def bounded_body(request: Request, limit: int) -> bytes:
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise HTTPException(422, "Запрос слишком большой")
            body.extend(chunk)
    except ClientDisconnect:
        raise HTTPException(422, "Запрос прерван") from None
    return bytes(body)


async def habit_context(
    request: Request, ctx: DiaryRequest, page: str, target: str | None,
) -> HabitContext:
    profile = await lock_diary_session(ctx)
    now = await check_locked_diary(request, ctx)
    token = ctx.settings.bot_token
    assert token is not None
    return HabitContext(
        ctx.session, profile, now, token.get_secret_value(), ctx.session_key, page, target, settings=ctx.settings,
    )


async def redraw_updated_checklists(request: Request, settings: Settings, checklist_ids: list[int]) -> None:
    # Повторно читаем актуальное состояние после commit. Telegram I/O не держит блокировки API.
    try:
        async with make_bot(settings, timeout=5).context() as bot, request.app.state.sessions() as session:
            for checklist_id in checklist_ids:
                await redraw_checklist(bot, session, checklist_id, request.app.state.clock.now())
    except (SQLAlchemyError, ValueError) as error:
        log.warning("Не удалось обновить сообщения чек-листов после настройки: %s", describe_error(error))


async def redraw_surveys(request: Request, settings: Settings, survey_ids: list[int]) -> None:
    # Ответ дан в Mini App: сообщение опроса в чате переходит к тому же вопросу или итогу.
    try:
        async with make_bot(settings, timeout=5).context() as bot, request.app.state.sessions() as session:
            for survey_id in survey_ids:
                update = await chat_update(session, survey_id, request.app.state.clock.now(), settings)
                if update is not None:
                    await edit_text(bot, *update)
    except (SQLAlchemyError, ValueError) as error:
        log.warning("Не удалось обновить сообщение опроса после ответа в Mini App: %s", describe_error(error))


class _LimitedBuffer(BytesIO):
    def write(self, data) -> int:
        if self.tell() + len(data) > PHOTO_LIMIT:
            raise ValueError("Файл слишком большой")
        return super().write(data)


async def download_photo(settings: Settings, file_id: str) -> bytes:
    # Ошибки Telegram могут содержать токен и file_id: наружу и в лог уходит только общий текст.
    try:
        async with make_bot(settings, timeout=15).context() as bot:
            file = await bot.get_file(file_id)
            if not file.file_path or (file.file_size or 0) > PHOTO_LIMIT:
                raise ValueError("Файл недоступен")
            buffer = _LimitedBuffer()
            await bot.download_file(file.file_path, destination=buffer, timeout=15)
            return buffer.getvalue()
    except Exception as error:  # noqa: BLE001
        log.warning("Не удалось получить фото дневника из Telegram: %s", describe_error(error))
        raise HTTPException(502, "Фото временно недоступно") from None


async def current_labels(request: Request) -> Labels:
    """Подписи из базы; если она недоступна — заводские: ошибка и страница нужны и тогда."""
    try:
        async with request.app.state.sessions() as session:
            return await load_labels(session)
    except Exception as error:  # noqa: BLE001 — любая неполадка базы не должна прятать исходный ответ
        log.warning("Не удалось прочитать подписи Mini App: %s", describe_error(error))
        return Labels()


async def error_response(request: Request, detail: str, status: int, *, explain: bool = False) -> JSONResponse:
    body: dict[str, object] = {"detail": (await current_labels(request)).translate(detail)}
    if explain:
        body["explain"] = True
    return JSONResponse(body, status_code=status)


def create_app(dist: Path = DIST) -> FastAPI:
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def prevent_api_caching(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(SQLAlchemyError)
    async def database_unavailable(_request: Request, error: SQLAlchemyError):
        log.error("База недоступна для Mini App: %s", describe_error(error))
        return JSONResponse({"detail": "Приложение временно недоступно"}, status_code=503)

    @app.exception_handler(HabitError)
    async def habit_error(request: Request, error: HabitError):
        return await error_response(request, str(error), error.status, explain=error.explain)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        error.detail = (await current_labels(request)).translate(error.detail)
        return await http_exception_handler(request, error)

    @app.exception_handler(AssignmentError)
    async def assignment_error(request: Request, error: AssignmentError):
        if error.code in {"not_found", "wrong_step", "not_setup", "direction_busy"}:
            return await error_response(request, STALE, 409)
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"ok": True}

    @app.get("/api/habits", response_model_exclude_none=True)
    async def get_habits(request: Request, ctx: Authorized, page: str = "home", target: str | None = None) -> Screen:
        if len(page) > 32 or (target is not None and len(target) > 128):
            raise HabitError("Некорректный адрес раздела")
        current = await habit_context(request, ctx, page, target)
        screen = await habit_screen(current)
        await ctx.session.commit()
        return screen

    @app.post("/api/habits", response_model_exclude_none=True)
    async def post_habits(request: Request, ctx: Authorized, background: BackgroundTasks) -> Screen:
        body = await bounded_body(request, JSON_BODY_LIMIT)
        try:
            data = HabitAction.model_validate_json(body)
        except ValidationError:
            raise HabitError("Проверьте действие и значение") from None
        current = await habit_context(request, ctx, "home", None)
        current.locate(data.action)
        try:
            await habit_screen(current)
        except HabitError as error:
            if error.status == 404:
                raise HabitError(STALE, 409) from None
            raise
        await current.apply(data)
        screen = await habit_screen(current)
        await ctx.session.commit()
        if current.redraw_ids:
            background.add_task(redraw_updated_checklists, request, ctx.settings, current.redraw_ids)
        if current.redraw_surveys:
            background.add_task(redraw_surveys, request, ctx.settings, current.redraw_surveys)
        return screen

    @app.get("/api/diary/photo/{message_id}/{index}")
    async def diary_photo(request: Request, ctx: Authorized, message_id: int, index: int) -> Response:
        await lock_diary_session(ctx)
        now = await check_locked_diary(request, ctx)
        if not (await food_journal.get_access(ctx.session, ctx.user_id, now)).is_open:
            raise HTTPException(403, "Дневник питания пока закрыт")
        entry = None
        if 0 < message_id < 2**63 and index >= 0:
            entry = await food_journal.get_entry(ctx.session, ctx.user_id, message_id)
        file_id = entry.photo_ids[index] if entry is not None and index < len(entry.photo_ids) else None
        await ctx.session.rollback()  # соединение с БД не держится, пока отвечает Telegram
        if file_id is None:
            raise HTTPException(404, "Фото не найдено")
        content = await download_photo(ctx.settings, file_id)
        return Response(content, media_type="image/jpeg", headers={"X-Content-Type-Options": "nosniff"})

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index(request: Request):
        file = dist / "index.html"
        if not file.is_file() or file.is_symlink():
            raise HTTPException(503, "Сборка Mini App недоступна")
        headers = {"Cache-Control": "no-cache"}
        texts = (await current_labels(request)).client()
        if texts:
            # «<» экранируется, чтобы текст из базы не мог закрыть тег script.
            data = json.dumps(texts, ensure_ascii=False).replace("<", "\\u003c")
            page = file.read_text(encoding="utf-8")
            if TEXTS_SLOT in page:
                return HTMLResponse(page.replace(TEXTS_SLOT, TEXTS_SLOT.replace("{}", data), 1), headers=headers)
        return FileResponse(file, headers=headers)

    assets = dist / "assets"
    if assets.is_dir() and not assets.is_symlink():
        app.mount("/assets", StaticFiles(directory=assets))
    return app


app = create_app()
