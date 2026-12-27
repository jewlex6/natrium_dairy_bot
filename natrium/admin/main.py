"""Точка запуска админки: `natrium-admin [--host 127.0.0.1] [--port 8010]`."""

import argparse
import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from natrium.admin.app import create_app
from natrium.config import get_settings
from natrium.db import make_engine, make_session_factory
from natrium.runtime_guard import ServiceNotReady, assert_service_ready, explain_not_ready
from natrium.runtime_logging import describe_error, protect_runtime_logs

log = logging.getLogger(__name__)


@asynccontextmanager
async def admin_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    try:
        engine = make_engine(database_url, hide_parameters=True)
    except Exception:
        raise ServiceNotReady("Сбой конфигурации подключения админки к базе") from None
    try:
        await assert_service_ready(engine)
        yield engine
    finally:
        await engine.dispose()


def create_runtime_app() -> FastAPI:
    """Фабрика для обычного запуска и дочернего процесса uvicorn --reload."""
    protect_runtime_logs()
    try:
        settings = get_settings()
        app = create_app(settings=settings)
    except Exception as error:
        log.error("Сбой конфигурации админки: %s", describe_error(error))
        raise ServiceNotReady("Сбой конфигурации админки") from None
    app_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def guarded_lifespan(application):
        try:
            async with admin_engine(settings.database_url) as engine:
                application.state.session_factory = make_session_factory(engine)
                async with app_lifespan(application):
                    yield
        except ServiceNotReady as error:
            log.error("%s", explain_not_ready(error))
            raise
        except Exception as error:
            log.error("Сбой запуска или работы админки: %s", describe_error(error))
            raise

    app.router.lifespan_context = guarded_lifespan
    return app


async def check_reload_supervisor() -> None:
    # Uvicorn открывает сокет в родителе до запуска lifespan дочернего процесса.
    async with admin_engine(get_settings().database_url):
        pass


def run() -> None:
    parser = argparse.ArgumentParser(prog="natrium-admin")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    if args.reload:
        try:
            asyncio.run(check_reload_supervisor())
        except ServiceNotReady as error:
            raise SystemExit(explain_not_ready(error)) from None
        except Exception as error:
            raise SystemExit(f"Сбой конфигурации админки: {describe_error(error)}") from None
    uvicorn.run(
        "natrium.admin.main:create_runtime_app", factory=True, host=args.host, port=args.port,
        reload=args.reload, proxy_headers=True, access_log=False, lifespan="on",
    )


if __name__ == "__main__":
    run()
