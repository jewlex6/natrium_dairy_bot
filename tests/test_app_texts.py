"""Подписи Mini App в базе и карта текстов по экранам."""

import json
import re
from collections import Counter
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import update

from natrium.diary_api import create_app
from natrium.models import BotText
from natrium.seed.app_texts import APP_TEXTS, DEFAULTS, client_json
from natrium.seed.text_sections import BOTH, SECTIONS, STATES
from natrium.seed.texts_data import BOT_TEXTS
from natrium.services.app_texts import DEFAULT_LABELS, Labels
from natrium.services.catalog import seed_catalog
from natrium.services.catalog_admin import ValidationFailed, validate_bot_text
from tests.factories import create_user
from tests.test_habit_api import TOKEN, authorization

ROOT = Path(__file__).parents[1]


@pytest.fixture
async def client(world, settings, clock, session_factory, tmp_path):
    app = create_app(tmp_path)
    app.state.settings = settings.model_copy(update={"bot_token": SecretStr(TOKEN)})
    app.state.clock = clock
    app.state.sessions = session_factory
    (tmp_path / "index.html").write_text((ROOT / "miniapp/index.html").read_text(encoding="utf-8"), encoding="utf-8")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def edit(session_factory, **bodies):
    async with session_factory.begin() as session:
        for key, body in bodies.items():
            changed = await session.execute(update(BotText).where(BotText.key == key.replace("__", ".")).values(body=body))
            assert changed.rowcount == 1, key


def test_every_seed_key_is_in_exactly_one_section():
    counts = Counter(key for section in SECTIONS for key in section.keys)
    assert [k for k, n in counts.items() if n > 1] == []
    assert set(counts) == {entry["key"] for entry in BOT_TEXTS}
    app_keys = {key for section in SECTIONS if section.group == "app" for key in section.keys}
    assert BOTH <= app_keys
    assert len({section.id for section in SECTIONS}) == len(SECTIONS)
    assert [view.state for view in next(s for s in SECTIONS if s.id == "errors").views] == list(STATES)


def test_registry_keys_and_descriptions():
    keys = [entry["key"] for entry in APP_TEXTS]
    assert len(keys) == len(set(keys))
    assert all(re.fullmatch(r"app\.[a-z0-9_.]+", key) and len(key) <= 64 for key in keys)
    assert all(entry["title"] and entry["body"] for entry in APP_TEXTS)
    assert all("{" not in entry["description"] for entry in BOT_TEXTS)


def test_client_json_is_up_to_date():
    path = ROOT / "miniapp/src/texts.json"
    assert path.read_text(encoding="utf-8") == client_json(), "обнови файл: natrium app-texts"


def test_labels():
    assert DEFAULT_LABELS.client() == {}
    with pytest.raises(KeyError):
        DEFAULT_LABELS("app.home.typo")
    t = Labels({"app.home.week_stage": "Неделя {week} {", "app.home.points": "одна форма"})
    assert t("app.home.week_stage", week=3, stage="1") == "Неделя 3 {"
    assert t.plural("app.home.points", 2) == "очка"
    assert [DEFAULT_LABELS.plural("app.setup.times", n) for n in (1, 3, 5)] == [
        "1 раз в неделю", "3 раза в неделю", "5 раз в неделю"]


@pytest.mark.parametrize("key, body", [
    ("app.nav.home", "Дом\nещё"),
    ("app.nav.home", "а" * 201),
    ("app.nav.home", "  "),
    ("app.home.week_stage", "Неделя {month}"),
    ("app.home.week_stage", "Неделя {week"),
    ("app.home.points", "очко|очка"),
    ("app.home.points", "очко||очков"),
])
def test_validation_rejects(key, body):
    with pytest.raises(ValidationFailed):
        validate_bot_text(key, DEFAULTS[key], body)


def test_validation_accepts_plain_text_with_angle_bracket():
    assert validate_bot_text("app.nav.home", "Главная", "Сон < 7 ч") == "Сон < 7 ч"


async def test_edit_is_visible_in_screens_index_and_errors(client, world, clock, session_factory):
    await create_user(world)
    headers = authorization(777, clock.now())
    screen = (await client.get("/api/habits", headers=headers, params={"page": "stats"})).json()
    assert "texts" not in screen
    assert '<script type="application/json" id="natrium-texts">{}</script>' in (await client.get("/")).text

    await edit(
        session_factory, app__nav__stats="Мои цифры", app__home__mark_in_telegram="</script> в чате",
        app__error__not_found="Тут пусто",
    )

    screen = (await client.get("/api/habits", headers=headers, params={"page": "stats"})).json()
    assert screen["title"] == "Мои цифры"
    assert screen["texts"] == {"app.nav.stats": "Мои цифры", "app.home.mark_in_telegram": "</script> в чате"}
    page = (await client.get("/")).text
    block = page.split('id="natrium-texts">')[1].split("</script>")[0]
    assert json.loads(block) == screen["texts"]
    error = await client.get("/api/habits", headers=headers, params={"page": "tasks", "target": "card:999999"})
    assert (error.status_code, error.json()["detail"]) == (404, "Тут пусто")


async def test_index_is_served_without_database(client, tmp_path):
    def broken():
        raise RuntimeError("нет базы")

    client._transport.app.state.sessions = broken
    response = await client.get("/")
    assert response.status_code == 200
    assert '<script type="application/json" id="natrium-texts">{}</script>' in response.text


async def test_stray_brace_in_database_does_not_break_screen(client, world, clock, session_factory):
    await create_user(world)
    await edit(session_factory, app__ach__lead="Медалей: {count} {")
    response = await client.get("/api/habits", headers=authorization(777, clock.now()), params={"page": "achievements"})
    assert response.status_code == 200
    assert response.json()["hero"]["text"].endswith(" {")


async def test_seed_keeps_edits(world, session_factory):
    await edit(session_factory, app__nav__home="Дом")
    async with session_factory.begin() as session:
        await seed_catalog(session)
    async with session_factory() as session:
        assert (await session.get(BotText, "app.nav.home")).body == "Дом"
