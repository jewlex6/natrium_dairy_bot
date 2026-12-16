"""CLI демо: demo-list, demo-seed, demo-prepare, demo-next-day."""

import asyncio

import pytest
from sqlalchemy import func, select

from natrium.cli import main
from natrium.config import get_settings
from natrium.models import Checklist, DemoState, TelegramUser
from natrium.services.demo.constants import SEED_PROFILES
from tests.demo_helpers import counts, dworld, make_demo_user  # noqa: F401

SEED_IDS = {p[1] for p in SEED_PROFILES}


@pytest.fixture
def cli_env(monkeypatch, database_url):
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("DEMO_MODE", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def run_cli(*argv: str) -> int:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, main, list(argv))  # у CLI свой asyncio.run


async def demo_users(world):
    async with world.session_factory() as s:
        return list((await s.scalars(select(TelegramUser).where(TelegramUser.is_demo.is_(True))
                                     .order_by(TelegramUser.telegram_id))).all())


async def test_seed_twice_gives_same_four_profiles(dworld, cli_env, capsys):
    assert await run_cli("demo-seed") == 0
    first = await demo_users(dworld)
    assert {u.telegram_id for u in first} == SEED_IDS and len(first) == 4
    by_tg = {u.telegram_id: u for u in first}
    snapshot = {u.id: await counts(dworld, u.id) for u in first}
    assert await run_cli("demo-seed") == 0
    second = await demo_users(dworld)
    assert [(u.id, u.telegram_id) for u in second] == [(u.id, u.telegram_id) for u in first]
    assert {u.id: await counts(dworld, u.id) for u in second} == snapshot
    async with dworld.session_factory() as s:
        states = {st.user_id: st.scenario for st in (await s.scalars(select(DemoState))).all()}
    assert [states[by_tg[p[1]].id] for p in SEED_PROFILES] == [p[0] for p in SEED_PROFILES]
    out = capsys.readouterr().out
    assert "Демо Аня" in out and "Демо Борис" in out and "База:" in out
    assert (await run_cli("demo-list")) == 0
    listing = capsys.readouterr().out
    assert "week_close" in listing and "Демо Глеб" in listing and "Следующий день" in listing


async def test_prepare_with_new_telegram_id_creates_demo_profile(dworld, cli_env, capsys):
    assert await run_cli("demo-prepare", "week_close", "--telegram-id", "424242", "--name", "Тест Аккаунт") == 0
    async with dworld.session_factory() as s:
        user = await s.scalar(select(TelegramUser).where(TelegramUser.telegram_id == 424242))
        assert user.is_demo and user.first_name == "Тест Аккаунт"
        assert await s.scalar(select(func.count()).select_from(Checklist).where(Checklist.user_id == user.id)) == 14
    assert await run_cli("demo-prepare", "expired", "--telegram-id", "424242") == 0  # повторная подготовка
    assert await run_cli("demo-next-day", "--telegram-id", "424242") == 0
    assert "Следующий день запрошен" in capsys.readouterr().out


async def test_prepare_refuses_plain_student_unless_marked(dworld, cli_env, capsys):
    uid = await make_demo_user(dworld, telegram_id=777, is_demo=False)
    before = await counts(dworld, uid)
    assert await run_cli("demo-prepare", "week_close", "--telegram-id", "777") == 1
    assert "не помечен как «демо»" in capsys.readouterr().err
    assert await counts(dworld, uid) == before
    assert await run_cli("demo-prepare", "week_close", "--user-id", str(uid)) == 1
    assert await run_cli("demo-next-day", "--telegram-id", "777") == 1
    assert await run_cli("demo-prepare", "week_close", "--telegram-id", "777", "--mark-demo") == 0
    assert (await demo_users(dworld))[0].telegram_id == 777
    assert (await counts(dworld, uid))["checklists"] == 14


async def test_unknown_scenario_is_refused(dworld, cli_env, capsys):
    assert await run_cli("demo-prepare", "nope", "--telegram-id", "424243") == 1
    assert "Нет сценария" in capsys.readouterr().err


async def test_commands_refuse_without_demo_mode(dworld, monkeypatch, database_url, capsys):
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    try:
        for argv in (["demo-list"], ["demo-seed"], ["demo-prepare", "week_close", "--telegram-id", "1"],
                     ["demo-next-day", "--user-id", "1"]):
            assert await run_cli(*argv) == 2
            assert "DEMO_MODE=true" in capsys.readouterr().err
    finally:
        get_settings.cache_clear()
    assert await demo_users(dworld) == []


def test_banner_warns_when_database_name_has_no_demo(monkeypatch, capsys):
    from natrium.cli import _demo_banner

    monkeypatch.setenv("DEMO_MODE", "true")
    for name, warned in (("natrium", True), ("natrium_demo", False)):
        monkeypatch.setenv("DATABASE_URL", f"postgresql+asyncpg://u:p@localhost:5442/{name}")
        get_settings.cache_clear()
        try:
            assert _demo_banner() is None  # предупреждение не блокирует
        finally:
            get_settings.cache_clear()
        out = capsys.readouterr()
        assert f"База: {name}" in out.out and ("нет «demo»" in out.err) is warned
