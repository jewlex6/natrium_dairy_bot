"""Проверка состава актуального каталога через команду обслуживания."""

import argparse
import asyncio

import pytest
from sqlalchemy import select

from natrium import cli
from natrium.models import Level, MiniChallenge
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
        session.add(MiniChallenge(key="archive.challenge", position=99, text="Старый челлендж"))
        await session.commit()

    assert await check() == 0

    async with session_factory() as session:
        challenge = await session.scalar(select(MiniChallenge).where(MiniChallenge.key == "challenge.01"))
        challenge.position = 100
        await session.commit()

    assert await check() == 2

    async with session_factory() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.vegetables"))
        challenge = await session.scalar(select(MiniChallenge).where(MiniChallenge.key == "challenge.01"))
        # Общие счётчики остаются прежними, но архивные ключи не замещают ожидаемые.
        level.key = "archive.vegetables"
        challenge.key = "archive.replacement"
        challenge.position = 1
        await session.commit()

    assert await check() == 2
    errors = capsys.readouterr().err
    assert "nutrition.vegetables" in errors
    assert "challenge.01" in errors
