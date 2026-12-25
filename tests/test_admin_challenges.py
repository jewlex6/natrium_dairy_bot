"""Мини-челленджи в админке: права, два места у уровня, конфликт по месту, журнал и предпросмотр без записи."""

import html
import re
from contextlib import aclosing

from sqlalchemy import func, select, update

from natrium.models import (
    AdminAuditEvent, Assignment, DirectionWeek, Level, LevelChallenge, TelegramUser, UserProfile,
)
from tests.test_admin_survey import sign_in
from tests.test_admin_web import CSRF_RE, app, client, login  # noqa: F401
from tests.test_progression import setup

URL = "/catalog/challenges"
CODES = ("nutrition", "sleep", "activity")
NASTY = """<b>жирный</b> "кавычки" & </textarea><script>alert(1)</script>"""


def page_url(code: str = "nutrition", path: str = URL) -> str:
    return f"{path}?direction={code}"


def form_data(page: str) -> dict[str, str]:
    """Форма направления такой, какой её отправил бы браузер без скрипта."""
    form = page.split("data-challenges-form", 1)[1].split("</form>", 1)[0]
    data = {name: html.unescape(value) for name, value in re.findall(r'<input[^>]*name="([^"]+)" value="([^"]*)"', form)}
    data |= {name: html.unescape(value) for name, value in
             re.findall(r'<textarea[^>]*name="([^"]+)"[^>]*>\n(.*?)</textarea>', form, re.S)}
    return data


async def form_of(client, code: str = "nutrition") -> dict[str, str]:
    return form_data((await client.get(page_url(code))).text)


def place(level_id: int, week: int, text: str | None = None, points: int | str = 50) -> dict[str, str]:
    key = f"{level_id}:{week}"
    if text is None:
        return {f"on:{key}": "0"}
    return {f"on:{key}": "1", f"text:{key}": text, f"points:{key}": str(points)}


async def save(client, data: dict, code: str = "nutrition"):
    return await client.post(page_url(code), data=data)


async def preview(client, data: dict, level_id: int, week: int, code: str = "nutrition"):
    return await client.post(page_url(code, f"{URL}/preview"), data=data | {"level": str(level_id), "week": str(week)})


async def level_of(session_factory, key: str) -> Level:
    async with session_factory() as s:
        return await s.scalar(select(Level).where(Level.key == key))


async def stored(session_factory, level_id: int) -> dict[int, tuple[str | None, int]]:
    async with session_factory() as s:
        rows = await s.scalars(select(LevelChallenge).where(LevelChallenge.level_id == level_id))
        return {row.week: (row.text, row.points) for row in rows}


def challenges_view(screen: dict) -> dict:
    return next(c["view"] for c in screen["cards"] if c.get("view", {}).get("type") == "challenges")


async def test_tabs_levels_and_readable_places(world, client, session_factory):
    uid = await setup(world, None)
    await login(client)
    first = (await client.get(URL)).text
    assert re.search(r'direction=nutrition" aria-current="page"', first)
    assert all(f'href="{page_url(code)}"' in first for code in CODES)
    async with session_factory() as s:
        levels = list(await s.scalars(
            select(Level).where(Level.direction_code == "nutrition", Level.is_active).order_by(Level.position)))
        empty = await s.scalar(
            select(func.count()).select_from(LevelChallenge).join(Level, Level.id == LevelChallenge.level_id)
            .where(Level.direction_code == "nutrition", Level.is_active, LevelChallenge.text.is_(None)))
    assert f'title="Пустых мест: {empty}"' in first
    for level in levels:
        assert f'id="level-{level.id}"' in first and f'data-rail-level="{level.id}"' in first
        assert f'<span class="le-sr">Уровень {level.position}. </span>' in first
        assert f'aria-label="Сложность {level.difficulty} из 5"' in first
        assert f'/catalog/levels/{level.id}?direction=nutrition' in first
    assert "сейчас 1 ученик" in first
    assert (await client.get(page_url("nope"))).status_code == 404

    # Снятый уровень виден, только пока на нём кто-то учится.
    async with session_factory.begin() as s:
        current = await s.scalar(select(Assignment.level_id).where(
            Assignment.user_id == uid, Assignment.direction_code == "nutrition", Assignment.status == "active"))
        other = next(level.id for level in levels if level.id != current)
        await s.execute(update(Level).where(Level.id.in_([current, other])).values(is_active=False))
    page = (await client.get(URL)).text
    assert f'id="level-{current}"' in page and f'id="level-{other}"' not in page
    assert "челленджи получают только те, кто ещё на нём" in page


async def test_save_text_points_gap_and_factory(world, client, session_factory):
    await login(client)
    level = await level_of(session_factory, "nutrition.water")
    seed = await stored(session_factory, level.id)
    assert seed[2] == (None, 50)
    data = await form_of(client)
    response = await save(client, data | place(level.id, 1, "Новый текст\r\nв две строки", 80)
                          | place(level.id, 2, "Бывший пропуск", 1000))
    assert response.headers["location"] == f"{URL}?direction=nutrition&saved=2"
    assert await stored(session_factory, level.id) == {1: ("Новый текст\nв две строки", 80), 2: ("Бывший пропуск", 1000)}
    page = (await client.get(response.headers["location"])).text
    assert "Сохранено: 2 места." in page and f'data-default-text="{seed[1][0]}"' in page
    async with session_factory() as s:
        audit = (await s.execute(select(AdminAuditEvent.action, AdminAuditEvent.object_key))).all()
    assert sorted(audit) == [("catalog.challenge.update", f"{level.id}:{week}") for week in (1, 2)]

    # Старая открытая форма без правок ничего не перетирает.
    assert (await save(client, data)).headers["location"].endswith("saved=0")
    assert (await stored(session_factory, level.id))[1][1] == 80

    data = await form_of(client)
    await save(client, data | place(level.id, 1))
    assert (await stored(session_factory, level.id))[1] == (None, 50)


async def test_own_level_starts_with_two_gaps(world, client, session_factory):
    await login(client)
    async with session_factory.begin() as s:
        template = await s.scalar(select(Level).where(Level.key == "nutrition.water"))
        values = {c.key: getattr(template, c.key) for c in Level.__table__.columns
                  if c.key not in ("id", "created_at", "updated_at", "seed_snapshot")}
        own = Level(**values | {"key": "custom.own", "title": "Свой уровень", "position": 99})
        s.add(own)
        await s.flush()
    data = await form_of(client)
    assert data[f"on:{own.id}:1"] == data[f"on:{own.id}:2"] == "0"
    assert (await save(client, data | place(own.id, 2, "Свой челлендж", 10))).status_code == 303
    assert await stored(session_factory, own.id) == {2: ("Свой челлендж", 10)}


async def test_errors_keep_input_and_write_nothing(world, client, session_factory):
    await login(client)
    level = await level_of(session_factory, "nutrition.water")
    before = await stored(session_factory, level.id)
    data = await form_of(client) | place(level.id, 1, "   ", 50)
    for points in ("0", "1001", "десять", ""):
        response = await save(client, data | place(level.id, 2, "Годный", points))
        assert response.status_code == 422, points
        assert "убери челлендж кнопкой «Убрать»" in response.text and "от 1 до 1000" in response.text
        assert response.text.count('aria-invalid="true"') == 2
        kept = form_data(response.text)
        assert kept[f"text:{level.id}:2"] == "Годный" and kept[f"points:{level.id}:2"] == points
    assert (await save(client, data | place(level.id, 1, "я" * 1001))).status_code == 422
    assert await stored(session_factory, level.id) == before

    other = await level_of(session_factory, "sleep.duration_7h")
    response = await save(client, data | place(level.id, 1, "Годный") | place(other.id, 1, "Чужое направление")
                          | {f"orig_on:{other.id}:1": "0"})
    assert response.status_code == 422 and "список уровней устарел" in response.text
    assert await stored(session_factory, level.id) == before


async def test_conflict_is_per_place_then_second_save_wins(world, client, session_factory):
    await login(client)
    level = await level_of(session_factory, "nutrition.water")
    data = await form_of(client)
    async with session_factory.begin() as s:
        await s.execute(update(LevelChallenge).where(
            LevelChallenge.level_id == level.id, LevelChallenge.week == 1).values(text="Чужое", points=70))
    mine = data | place(level.id, 1, "Моё", 60) | place(level.id, 2, "Второе моё", 20)
    response = await save(client, mine)
    assert response.status_code == 409
    assert response.text.count("изменено в другом окне") == 1 and "<span>Чужое</span> · 70 очков" in response.text
    assert await stored(session_factory, level.id) == {1: ("Чужое", 70), 2: (None, 50)}
    again = form_data(response.text)
    assert again[f"text:{level.id}:1"] == "Моё" and again[f"orig_text:{level.id}:1"] == "Чужое"
    assert (await save(client, again)).headers["location"].endswith("saved=2")
    assert await stored(session_factory, level.id) == {1: ("Моё", 60), 2: ("Второе моё", 20)}


async def test_permissions(world, app, session_factory):
    level = await level_of(session_factory, "nutrition.water")
    before = await stored(session_factory, level.id)
    change = place(level.id, 1, "Взлом") | {f"orig_on:{level.id}:1": "0"}
    support, _page = await sign_in(app, session_factory, "support")
    editor_client, _page = await sign_in(app, session_factory, "catalog_editor")
    async with aclosing(support), aclosing(editor_client):
        assert (await support.get(URL)).status_code == 403
        csrf = CSRF_RE.search((await support.get("/users")).text).group(1)
        assert (await preview(support, {"csrf_token": csrf}, level.id, 1)).status_code == 403
        assert (await save(support, {"csrf_token": csrf} | change)).status_code == 403
        assert await stored(session_factory, level.id) == before

        data = await form_of(editor_client)
        assert (await preview(editor_client, data, level.id, 1)).status_code == 200
        assert (await save(editor_client, data | place(level.id, 1, "Взлом"))).status_code == 303
        assert (await stored(session_factory, level.id))[1] == ("Взлом", 50)


async def test_markup_stays_text(world, client, session_factory):
    await login(client)
    level = await level_of(session_factory, "nutrition.water")
    data = await form_of(client) | place(level.id, 1, NASTY)
    result = (await preview(client, data, level.id, 1)).json()
    assert "&lt;script&gt;" in result["chat"]["text"] and "<script>" not in result["chat"]["text"]
    assert (await save(client, data)).status_code == 303
    page = (await client.get(URL)).text
    assert "<script>alert" not in page and form_data(page)[f"text:{level.id}:1"] == NASTY
    editor = (await client.get(f"/catalog/levels/{level.id}?direction=nutrition")).text
    assert "<script>alert" not in editor and f'{URL}?direction=nutrition#level-{level.id}' in editor


async def test_preview_shows_chosen_level_and_week_and_writes_nothing(world, client, session_factory):
    await login(client)

    async def snapshot() -> list:
        async with session_factory() as s:
            return [
                (await s.execute(select(model.__table__).order_by(*model.__table__.primary_key))).all()
                for model in (LevelChallenge, TelegramUser, UserProfile, Assignment, DirectionWeek)
            ]

    before = await snapshot()
    for code in CODES:
        async with session_factory() as s:
            levels = list(await s.scalars(
                select(Level).where(Level.direction_code == code, Level.is_active).order_by(Level.position)))
        data = await form_of(client, code)
        for level in (levels[0], levels[len(levels) // 2], levels[-1]):
            for week in (1, 2):
                text = f"Черновик {level.id} неделя {week}"
                response = await preview(client, data | place(level.id, week, text, 33), level.id, week, code)
                assert response.status_code == 200, response.text
                body = response.json()
                rows = challenges_view(body["screen"])["rows"]
                row = next(r for r in rows if r["code"] == code)
                assert (row["text"], row["points"], row["expanded"]) == (text, 33, True)
                assert [r["code"] for r in rows if r.get("expanded")] == [code]
                assert text in body["chat"]["text"] and body["chat"]["buttons"]
        level = levels[0]
        gap = (await preview(client, data | place(level.id, 1), level.id, 1, code)).json()
        row = next(r for r in challenges_view(gap["screen"])["rows"] if r["code"] == code)
        assert "text" not in row and "mark" not in row and row["expanded"]
        opened = await preview(client, data | place(level.id, 1, ""), level.id, 1, code)
        assert opened.status_code == 200
        assert (await preview(client, data | place(level.id, 1, "x", 0), level.id, 1, code)).status_code == 422
        assert (await preview(client, data, level.id, 3, code)).status_code == 404
    assert await snapshot() == before
