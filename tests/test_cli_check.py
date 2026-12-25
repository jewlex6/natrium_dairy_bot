"""Проверка состава актуального каталога через команду обслуживания."""

import argparse
import asyncio

import pytest
from sqlalchemy import delete, select

from natrium import cli
from natrium.models import Level, LevelChallenge
from natrium.services.catalog import seed_catalog


@pytest.mark.asyncio
async def test_check_requires_seed_keys_and_accepts_admin_edits(session_factory, settings, monkeypatch, capsys):
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    # CLI запускает собственный цикл asyncio, поэтому вызываем его в отдельном потоке.
    async def check():
        return await asyncio.to_thread(cli.cmd_check, argparse.Namespace())

    assert await check() == 2
    async with session_factory() as session:
        await seed_catalog(session)
        await session.commit()

    assert await check() == 0

    async with session_factory() as session:
        levels = list((await session.scalars(
            select(Level).where(Level.direction_code == "nutrition").order_by(Level.position)
        )).all())
        levels[0].position, levels[1].position = levels[1].position, levels[0].position
        levels[0].is_active = False
        await session.commit()

    assert await check() == 0

    async with session_factory() as session:
        level_id = await session.scalar(select(Level.id).where(Level.key == "nutrition.vegetables"))
        # Пропуск — это строка без текста; отсутствие самой строки у уровня каталога — поломка сида.
        await session.execute(delete(LevelChallenge).where(
            LevelChallenge.level_id == level_id, LevelChallenge.week == 2))
        await session.commit()

    assert await check() == 2
    assert "Нет мест мини-челленджей у уровней: nutrition.vegetables" in capsys.readouterr().err

    async with session_factory() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        # Архивный ключ не замещает ожидаемый.
        level.key = "archive.vegetables"
        await session.commit()

    assert await check() == 2
    errors = capsys.readouterr().err
    assert "nutrition.vegetables" in errors
