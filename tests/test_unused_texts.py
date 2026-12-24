"""Шаблоны старых экранов чата убраны из сида и из базы."""

import asyncio
import importlib

from alembic import command
from sqlalchemy import select, text

from natrium.cli import alembic_config
from natrium.models import BotText
from natrium.seed.texts_data import BOT_TEXTS
from natrium.services.catalog import seed_catalog

UNUSED = importlib.import_module("natrium.migrations.versions.0028_unused_bot_texts").UNUSED_KEYS


async def test_migration_removes_only_unused_texts(engine, session_factory, database_url):
    assert len(set(UNUSED)) == len(UNUSED) == 194
    assert not set(UNUSED) & {record["key"] for record in BOT_TEXTS}
    cfg = alembic_config(database_url)
    async with session_factory() as s:
        await seed_catalog(s)
        s.add_all(BotText(key=key, description="старый", body="старый") for key in UNUSED)
        s.add(BotText(key="custom.kept", description="чужой", body="остаётся"))
        await s.commit()
    await asyncio.to_thread(command.downgrade, cfg, "0027")
    await asyncio.to_thread(command.upgrade, cfg, "head")
    async with session_factory() as s:
        assert set(await s.scalars(select(BotText.key))) == {r["key"] for r in BOT_TEXTS} | {"custom.kept"}
        assert (await s.execute(text("SELECT count(*) FROM bot_texts WHERE body = 'старый'"))).scalar_one() == 0
