"""Тесты работают с настоящим PostgreSQL. База из TEST_DATABASE_URL создаётся, если её нет,
и очищается: имя обязано заканчиваться на _test."""

import asyncio
import os
from datetime import UTC, datetime
from importlib import import_module

import asyncpg
import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from natrium.cli import alembic_config
from natrium.clock import FixedClock
from natrium.config import Settings
from natrium.db import Base, make_session_factory

DEFAULT_TEST_URL = "postgresql+asyncpg://natrium:natrium@localhost:5442/natrium_test"


def _asyncpg_dsn(url, database: str) -> str:
    u = url.set(drivername="postgresql", database=database)
    return u.render_as_string(hide_password=False)


async def _prepare(url_str: str) -> None:
    url = make_url(url_str)
    admin = await asyncpg.connect(_asyncpg_dsn(url, "postgres"))
    try:
        exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database)
        if not exists:
            await admin.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await admin.close()
    conn = await asyncpg.connect(_asyncpg_dsn(url, url.database))
    try:
        await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_URL)
    if not (make_url(url).database or "").endswith("_test"):
        raise RuntimeError("TEST_DATABASE_URL должна указывать на базу с суффиксом _test")
    asyncio.run(_prepare(url))
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture
async def engine(database_url):
    eng = create_async_engine(database_url, poolclass=NullPool)
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with eng.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        await conn.execute(text("INSERT INTO deletion_log_state (id) VALUES (1)"))
        # заводской опрос создаёт миграция, а TRUNCATE его удаляет
        await conn.run_sync(import_module("natrium.migrations.versions.0031_survey_form").insert_defaults)
    yield eng
    await eng.dispose()


@pytest.fixture
def session_factory(engine):
    return make_session_factory(engine)


@pytest.fixture
async def session(session_factory):
    async with session_factory() as s:
        yield s


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(datetime(2026, 12, 8, 9, 0, tzinfo=UTC))


@pytest.fixture
def settings(database_url) -> Settings:
    return Settings(_env_file=None, database_url=database_url, bot_token=None, support_contact="@natrium_test",
                    bootstrap_admin_username=None, bootstrap_admin_password=None)


@pytest.fixture
async def world(session_factory, clock, settings):
    from tests.factories import make_world

    return await make_world(session_factory, clock, settings)
