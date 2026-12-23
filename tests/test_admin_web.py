"""Админка, фаза B: страницы и формы по HTTP (ученики, карточка, каталог, опросы, доступ без входа, экранирование)."""

import asyncio
import re
from datetime import time, timedelta
from html.parser import HTMLParser

import httpx
import pytest
from sqlalchemy import func, select, update

from natrium.admin.app import create_app
from natrium.models import (
    AccessPeriod,
    BotText,
    ContentItem,
    Level,
    MiniChallenge,
    Survey,
    SurveyAnswer,
    TelegramUser,
)
from natrium.services import assignments as asg
from natrium.services.admins import create_admin
from natrium.services.schedule import MORNING
from natrium.services.texts import text
from tests.factories import create_user, slot_of
from tests.test_admin_catalog import TEXT_FIELDS, assignment_of, form, get_level, miniapp_task
from tests.test_progression import START, play, setup

PASSWORD = "correct horse battery"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
STAMP_RE = re.compile(r'name="updated_at" value="([^"]+)"')
KEY_RE = re.compile(r'name="request_key" value="([^"]+)"')


@pytest.fixture
async def app(session_factory, settings, clock):
    async with session_factory() as s:
        await create_admin(s, "anton", PASSWORD)
        await s.commit()
    return create_app(settings=settings, session_factory=session_factory, clock=clock)


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
        yield c


async def login(client) -> str:
    page = await client.get("/login")
    token = CSRF_RE.search(page.text).group(1)
    r = await client.post("/login", data={"username": "anton", "password": PASSWORD, "csrf_token": token,
                                          "next": "/users"})
    assert r.status_code == 303
    return CSRF_RE.search((await client.get("/users")).text).group(1)


async def count(session_factory, model) -> int:
    async with session_factory() as s:
        return await s.scalar(select(func.count()).select_from(model))


async def level_form_data(client, level: Level, csrf: str, **over) -> dict[str, str]:
    page = await client.get(f"/catalog/levels/{level.id}?direction={level.direction_code}")
    assert page.status_code == 200
    return {**form(level, **over), "csrf_token": csrf, "direction": level.direction_code,
            "updated_at": STAMP_RE.search(page.text).group(1)}


async def new_level_form_data(client, csrf: str, direction: str, **over) -> dict[str, str]:
    page = await client.get(f"/catalog/levels/new?direction={direction}")
    assert page.status_code == 200
    key = KEY_RE.search(page.text)
    assert key
    data = {
        "csrf_token": csrf, "direction": direction, "request_key": key.group(1),
        "title": "Новый уровень QA", "task_text": "Описание задачи", "checklist_template": "Новая строка",
        "why_text": "Причина", "plan_b_text": "План Б", "materials_text": "", "prep_step_text": "",
        "target_per_week": "4", "min_start_per_week": "", "plan_b_target_per_week": "",
        "target_choices": "", "difficulty": "2", "cadence": "daily", "report_scope": "day",
    }
    data.update(over)
    return data


class LevelFormValues(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values: dict[str, str] = {}
        self.select_name: str | None = None
        self.select_default: str | None = None
        self.option_rows: dict[str, list[dict[str, str | bool]]] = {}
        self.current_option: dict[str, str | bool] | None = None
        self.textarea_name: str | None = None
        self.textarea: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name"):
            self.values[attrs["name"]] = attrs.get("value", "")
        elif tag == "select" and attrs.get("name"):
            self.select_name = attrs["name"]
            self.select_default = None
        elif tag == "option" and self.select_name:
            value = attrs.get("value", "")
            if self.select_default is None or "selected" in attrs:
                self.select_default = value
            self.current_option = {
                "value": value,
                "title": attrs.get("data-difficulty-title", ""),
                "selected": "selected" in attrs,
                "text": "",
            }
        elif tag == "textarea" and attrs.get("name"):
            self.textarea_name = attrs["name"]
            self.textarea = []

    def handle_data(self, data):
        if self.textarea_name:
            self.textarea.append(data)
        if self.current_option is not None:
            self.current_option["text"] += data

    def handle_endtag(self, tag):
        if tag == "option" and self.current_option is not None and self.select_name:
            self.option_rows.setdefault(self.select_name, []).append(self.current_option)
            self.current_option = None
        elif tag == "select" and self.select_name:
            if self.select_default is not None:
                self.values[self.select_name] = self.select_default
            self.select_name = None
            self.select_default = None
        elif tag == "textarea" and self.textarea_name:
            self.values[self.textarea_name] = "".join(self.textarea)
            self.textarea_name = None


# --- 3. выдача и продление из карточки ---------------------------------------------------------------------------

async def test_grant_from_card_notice_duplicate_and_history(world, client, session_factory):
    uid = await setup(world, {}, access_days=None)
    csrf = await login(client)
    card = (await client.get(f"/users/{uid}")).text
    assert "Выдать на 28 дн." in card and "Доступ ещё не выдавали" in card
    key = KEY_RE.search(card).group(1)
    r = await client.post(f"/users/{uid}/access", data={"csrf_token": csrf, "request_key": key, "return_to": "card"})
    assert r.status_code == 303 and r.headers["location"].startswith(f"/users/{uid}?done=")
    assert r.headers["location"].endswith(tuple("0123456789")) and "#period-" in r.headers["location"]
    page = (await client.get(r.headers["location"].split("#")[0])).text
    assert "Доступ выдан на 28 дн." in page and "активен" in page
    assert ">anton<" in page and "Выдача" in page and "28" in page
    period_id = r.headers["location"].split("done=")[1].split("#")[0]
    assert f'id="period-{period_id}" class="highlight"' in page
    # тот же ключ ещё раз — второго периода нет
    r2 = await client.post(f"/users/{uid}/access", data={"csrf_token": csrf, "request_key": key, "return_to": "card"})
    assert "dup=1" in r2.headers["location"]
    assert "Повторный запрос" in (await client.get(r2.headers["location"].split("#")[0])).text
    assert await count(session_factory, AccessPeriod) == 1
    # продление новой формой
    page = (await client.get(f"/users/{uid}")).text
    assert "Продлить на 28 дн." in page
    key2 = KEY_RE.search(page).group(1)
    r3 = await client.post(f"/users/{uid}/access", data={"csrf_token": csrf, "request_key": key2, "return_to": "card"})
    assert "Доступ продлён на 28 дн." in (await client.get(r3.headers["location"].split("#")[0])).text
    page = (await client.get(f"/users/{uid}")).text
    assert page.count("Продление") == 1 and page.count("Выдача") == 1
    # CSRF обязателен
    assert (await client.post(f"/users/{uid}/access", data={"request_key": key2, "return_to": "card"})).status_code == 403


async def test_list_filters_columns_and_access_form_keeps_filter(world, client):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 3})
    csrf = await login(client)
    page = (await client.get("/users")).text
    assert '<details class="mobile-nav">' in page and "<summary>Меню</summary>" in page
    assert '<a href="/users" aria-current="page">Ученики</a>' in page
    assert '<label for="student-query">Имя, @username или Telegram ID</label>' in page
    help_block = re.search(r'<details class="access-help">(.*?)</details>', page, re.DOTALL).group(1)
    assert "<summary>Как работает доступ</summary>" in help_block
    assert "Срок доступа считают сутками по UTC" in help_block and "после закрытия 28-го дня" in help_block
    for title in ("Все", "Активный", "Истёкший", "Без доступа", "Последняя отметка", "Неделя"):
        assert title in page
    assert f'href="/users/{uid}"' in page and "ещё не отмечал" not in page
    active = (await client.get("/users?access=active")).text
    assert "Аня" in active and 'access=active" class="on" aria-current="page"' in active
    assert "Никого" not in (await client.get("/users?access=active&q=anya")).text
    none = (await client.get("/users?access=none")).text
    assert "Аня" not in none and "В этой группе пока никого нет" in none
    assert "Аня" not in (await client.get("/users?access=expired")).text
    assert "Аня" in (await client.get("/users?access=bogus")).text
    # поиск сохраняется в ссылках фильтров
    assert "/users?q=anya&amp;access=none" in (await client.get("/users?q=anya")).text.replace("&amp;", "&amp;")
    # выдача из списка возвращает на тот же фильтр
    key = KEY_RE.search((await client.get("/users")).text).group(1)
    r = await client.post(f"/users/{uid}/access", data={"csrf_token": csrf, "request_key": key, "access": "active",
                                                          "q": "anya"})
    assert r.headers["location"].startswith("/users?q=anya&access=active&page=1&done=")


async def test_empty_student_list_and_missing_card(client):
    await login(client)
    for path, message in (
        ("/users", "Пока никто не написал боту /start"),
        ("/users?access=expired", "В этой группе пока никого нет."),
        ("/users?q=synthetic", "Никого не нашли по запросу «synthetic»."),
    ):
        page = await client.get(path)
        assert page.status_code == 200 and f'<p class="empty">{message}' in page.text
        assert 'aria-label="Список учеников"' not in page.text
        assert "<summary>Как работает доступ</summary>" in page.text

    missing = await client.get("/users/987654")
    assert missing.status_code == 404
    assert '<p class="alert error" role="alert">' in missing.text


# --- 2. карточка ------------------------------------------------------------------------------------------------

async def test_card_blocks_and_week_results(world, client):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 6, "sleep": 5, "activity": 3})
    await play(world, uid, 2, {"nutrition": 2}, close=False, days=3)
    await login(client)
    page = (await client.get(f"/users/{uid}")).text
    assert '<a href="/users" aria-current="location">Ученики</a>' in page
    assert 'role="table" aria-label="Недельные результаты"' in page
    for label in ("Неделя", "🥦 Питание", "Заполнено"):
        assert f'<span class="mobile-label" aria-hidden="true">{label}</span>' in page
    for block in ("Сводка", "Доступ", "История доступа", "Текущие задания", "Недельные результаты",
                  "История чек-листов", "Очки и достижения", "Опросы"):
        assert block in page
    assert "неделя 2 · этап 1 «Фундамент»" in page
    assert "<strong>6 из 6</strong>" in page and "<strong>5 из 6</strong>" in page and "<strong>3 из" in page
    assert "<strong>2 из 6</strong>" in page and "идёт" in page  # текущая неделя
    assert "Опрос не проходил" in page and "Демо-панель" not in page and "Сценарии появятся" not in page
    assert page.count('<article class="cl">') == 10


async def test_card_checklist_pagination_and_odd_params(world, client):
    uid = await setup(world, None)
    await play(world, uid, 1, {})
    await play(world, uid, 2, {})
    await play(world, uid, 3, {}, close=False, days=3)  # 17 чек-листов
    await login(client)
    page = (await client.get(f"/users/{uid}")).text
    assert page.count('<article class="cl">') == 14 and "Страница 1 из 2" in page
    page2 = (await client.get(f"/users/{uid}?cl_page=2&weeks=1")).text
    assert page2.count('<article class="cl">') == 3 and "Страница 2 из 2" in page2
    for query in ("cl_page=0", "cl_page=999", "weeks=0", "weeks=500", "cl_page=-4&weeks=-1"):
        assert (await client.get(f"/users/{uid}?{query}")).status_code == 200, query
    assert (await client.get("/users/987654")).status_code == 404


async def test_card_empty_states_and_surveys(world, client, session_factory):
    uid = await setup(world, None, onboarded=False)
    async with session_factory() as s:
        survey = Survey(user_id=uid, stage=1, status="completed", completed_at=world.clock.now())
        s.add(survey)
        await s.flush()
        for key, answer in (("mood", "great"), ("hardest", "sleep")):
            s.add(SurveyAnswer(survey_id=survey.id, user_id=uid, question_key=key, answer=answer,
                                 answered_at=world.clock.now()))
        await s.commit()
    await login(client)
    page = (await client.get(f"/users/{uid}")).text
    assert "Чек-листов ещё не было" in page and "ещё не отмечал" in page
    assert "Как прошёл этап?" in page and "Отлично" in page and "Что было труднее всего?" in page
    assert "Опрос не проходил" not in page
    overview = (await client.get("/surveys")).text
    assert "Отлично" in overview and f'href="/users/{uid}"' in overview
    assert "Отлично" in (await client.get("/surveys?stage=1")).text
    assert "ответов пока нет" in (await client.get("/surveys?stage=2")).text


# --- 4. правка уровня по HTTP ------------------------------------------------------------------------------------

async def test_level_edit_over_http_reaches_next_checklist_and_tasks(world, client, session_factory):
    uid = await setup(world, None)
    await world.tick(slot_of(START, MORNING, time(8, 30)))
    (old_cl,) = await world.checklists(uid)
    old_line = next(x.text for x in await world.lines(old_cl.id) if x.direction_code == "nutrition")
    world.clock.set(slot_of(START, MORNING, time(8, 31)))
    csrf = await login(client)
    level = await get_level(world, "nutrition.vegetables")
    data = await level_form_data(client, level, csrf, title="Овощи 2.0", task_text="Новое задание по овощам",
                                 checklist_template="Овощи по-новому", target_per_week="5", min_start_per_week="2")
    r = await client.post(f"/catalog/levels/{level.id}", data=data)
    assert r.status_code == 303 and "saved=1" in r.headers["location"] and "n=1" in r.headers["location"]
    page = (await client.get(r.headers["location"])).text
    assert "Сохранено. Текст обновлён в 1 текущих заданиях; частоты применятся к новым назначениям." in page
    assert 'value="Овощи 2.0"' in page
    # уровень и снимок: тексты — да, частота снимка — нет
    after = await get_level(world, "nutrition.vegetables")
    assert (after.title, after.target_per_week, after.min_start_per_week) == ("Овощи 2.0", 5, 2)
    snap = (await assignment_of(world, uid, "nutrition")).level_snapshot
    assert snap["title"] == "Овощи 2.0" and snap["target_per_week"] == 6
    # выданная строка прежняя, следующий чек-лист и «Мои задания» — новые
    assert next(x.text for x in await world.lines(old_cl.id) if x.direction_code == "nutrition") == old_line
    await world.tick(slot_of(START + timedelta(days=1), MORNING, time(8, 30)))
    day2 = await world.checklist(uid, START + timedelta(days=1))
    assert "Овощи по-новому" in next(x.text for x in await world.lines(day2.id) if x.direction_code == "nutrition")
    async with session_factory() as s:
        body = await miniapp_task(s, uid, "nutrition", world.clock.now())
    assert "Новое задание по овощам" in body and "Овощи 2.0" in body


@pytest.mark.parametrize("over,field", [
    ({"target_per_week": "0"}, "target_per_week"),
    ({"target_per_week": "8"}, "target_per_week"),
    ({"target_per_week": "abc"}, "target_per_week"),
    ({"min_start_per_week": "7"}, "min_start_per_week"),
    ({"target_choices": "1, 2"}, "target_choices"),
    ({"checklist_template": "Строка {unknown}"}, "checklist_template"),
    ({"checklist_template": "Строка {"}, "checklist_template"),
    ({"title": ""}, "title"),
])
async def test_level_422_keeps_values_and_database(world, client, session_factory, over, field):
    uid = await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, "nutrition.vegetables")
    snap_before = (await assignment_of(world, uid, "nutrition")).level_snapshot
    data = await level_form_data(client, level, csrf, **over)
    r = await client.post(f"/catalog/levels/{level.id}", data=data)
    assert r.status_code == 422
    assert "Не сохранено" in r.text
    shown = list(over.values())[0]
    assert shown in r.text  # введённое значение осталось в форме
    assert f'<span class="field-error" role="alert">' in r.text
    after = await get_level(world, "nutrition.vegetables")
    assert all(getattr(after, f) == getattr(level, f) for f in TEXT_FIELDS + ("target_per_week",))
    assert after.updated_at == level.updated_at
    assert (await assignment_of(world, uid, "nutrition")).level_snapshot == snap_before


async def test_level_conflict_409_and_repeat_submit(world, client, session_factory):
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, "nutrition.vegetables")
    data = await level_form_data(client, level, csrf, why_text="Моё «зачем»")
    # кто-то другой правит тот же уровень после открытия формы
    async with session_factory() as s:
        other = await s.get(Level, level.id)
        other.why_text = "Чужое «зачем»"
        await s.commit()
    r = await client.post(f"/catalog/levels/{level.id}", data=data)
    assert r.status_code == 409 and "Запись уже изменили, обнови страницу" in r.text
    assert (await get_level(world, "nutrition.vegetables")).why_text == "Чужое «зачем»"
    # повтор той же формы после успешного сохранения — успех без второго эффекта
    fresh = await level_form_data(client, await get_level(world, "nutrition.vegetables"), csrf, why_text="Итог")
    first = await client.post(f"/catalog/levels/{level.id}", data=fresh)
    stamp = (await get_level(world, "nutrition.vegetables")).updated_at
    second = await client.post(f"/catalog/levels/{level.id}", data=fresh)
    assert first.status_code == second.status_code == 303 and "same=1" in second.headers["location"]
    assert (await get_level(world, "nutrition.vegetables")).updated_at == stamp
    assert "Без изменений" in (await client.get(second.headers["location"])).text
    # без CSRF — 403, БД не тронута
    bad = {**fresh, "why_text": "Хакер"}
    bad.pop("csrf_token")
    assert (await client.post(f"/catalog/levels/{level.id}", data=bad)).status_code == 403
    assert (await get_level(world, "nutrition.vegetables")).why_text == "Итог"


async def test_level_form_edits_difficulty_over_http(world, client):
    await setup(world, None)
    csrf = await login(client)
    level = await get_level(world, "nutrition.protein")
    assert level.difficulty == 1
    page = (await client.get(f"/catalog/levels/{level.id}?direction=nutrition")).text
    parser = LevelFormValues()
    parser.feed(page)
    options = parser.option_rows["difficulty"]
    titles = {"1": "Разминка", "2": "Рабочий вес", "3": "Тяжело", "4": "Зверски", "5": "Нереально"}
    assert [option["value"] for option in options] == list(titles)
    assert [option["selected"] for option in options] == [True, False, False, False, False]
    for option in options:
        value = str(option["value"])
        assert option["title"] == titles[value]
        assert str(option["text"]).strip() == f"{value} · {titles[value]}"
    data = await level_form_data(client, level, csrf, difficulty="4")
    saved = await client.post(f"/catalog/levels/{level.id}", data=data)
    assert saved.status_code == 303
    level = await get_level(world, "nutrition.protein")
    assert level.difficulty == 4
    edited_page = await client.get(f"/catalog/levels/{level.id}?direction=nutrition")
    parser = LevelFormValues()
    parser.feed(edited_page.text)
    assert [option["selected"] for option in parser.option_rows["difficulty"]] == [False, False, False, True, False]
    assert "Сложность 4" in (await client.get(f"/catalog/levels?direction=nutrition")).text
    bad = await level_form_data(client, level, csrf, difficulty="9")
    rejected = await client.post(f"/catalog/levels/{level.id}", data=bad)
    assert rejected.status_code == 422 and "Сложность: нужно число от 1 до 5" in rejected.text
    assert (await get_level(world, "nutrition.protein")).difficulty == 4


async def test_level_form_requires_direction_on_get_and_checks_hidden_direction(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    level = await get_level(world, "nutrition.protein")
    missing = await client.get(f"/catalog/levels/{level.id}", follow_redirects=False)
    assert missing.status_code == 303 and missing.headers["location"] == "/catalog/levels"
    data = await level_form_data(client, level, csrf, title="Подмена направления")
    forged = {**data, "direction": "sleep"}
    response = await client.post(f"/catalog/levels/{level.id}", data=forged)
    assert response.status_code == 404
    assert (await get_level(world, "nutrition.protein")).title == level.title
    missing = {key: value for key, value in data.items() if key != "direction"}
    response = await client.post(f"/catalog/levels/{level.id}", data=missing)
    assert response.status_code == 422
    assert (await get_level(world, "nutrition.protein")).title == level.title


async def test_every_seeded_level_form_round_trips_without_changing_system_rules(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    async with session_factory() as session:
        seeded = list((await session.scalars(select(Level).order_by(Level.direction_code, Level.position))).all())
    for original in seeded:
        page = await client.get(f"/catalog/levels/{original.id}?direction={original.direction_code}")
        assert page.status_code == 200
        values = LevelFormValues()
        values.feed(page.text)
        payload = {**values.values, "csrf_token": csrf, "direction": original.direction_code}
        saved = await client.post(f"/catalog/levels/{original.id}", data=payload)
        assert saved.status_code == 303, (original.key, saved.status_code, saved.text)
        assert "same=1" in saved.headers["location"], original.key
        current = await get_level(world, original.key)
        assert all(getattr(current, column.name) == getattr(original, column.name)
                   for column in Level.__table__.columns), original.key


async def test_new_level_form_creates_at_tail_and_rejects_bad_or_replayed_request(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    no_direction = await client.get("/catalog/levels/new", follow_redirects=False)
    assert no_direction.status_code == 303 and no_direction.headers["location"] == "/catalog/levels"
    before = await levels_of(session_factory, "nutrition")
    original_positions = {row.id: row.position for row in before}

    invalid = await new_level_form_data(client, csrf, "nutrition", cadence="weekly", report_scope="night")
    rejected = await client.post("/catalog/levels/new", data=invalid)
    assert rejected.status_code == 422
    assert {row.id: row.position for row in await levels_of(session_factory, "nutrition")} == original_positions

    invalid_key = await new_level_form_data(client, csrf, "nutrition", request_key="x" * 32)
    rejected_key = await client.post("/catalog/levels/new", data=invalid_key)
    assert rejected_key.status_code == 422
    assert 'value="Новый уровень QA"' in rejected_key.text
    refreshed_key = KEY_RE.search(rejected_key.text)
    assert refreshed_key and re.fullmatch(r"[0-9a-f]{32}", refreshed_key.group(1))
    assert refreshed_key.group(1) != "x" * 32
    assert {row.id: row.position for row in await levels_of(session_factory, "nutrition")} == original_positions

    valid = await new_level_form_data(
        client, csrf, "nutrition", cadence="weekly", report_scope="day", position="1", tier="main",
        key="nutrition.forged",
    )
    created = await client.post("/catalog/levels/new", data=valid, follow_redirects=False)
    assert created.status_code == 303
    assert "direction=nutrition" in created.headers["location"] and "created=" in created.headers["location"]
    levels = await levels_of(session_factory, "nutrition")
    new = levels[-1]
    assert new.position == before[-1].position + 1 and new.tier == "advanced"
    assert new.key.startswith("nutrition.custom_") and new.cadence == "weekly" and new.report_scope == "day"
    assert {row.id: row.position for row in levels if row.id in original_positions} == original_positions
    uid = await create_user(world, telegram_id=78331, levels={})
    async with session_factory() as session:
        issued = await asg.create_setup_assignment(session, uid, await session.get(Level, new.id))
        await session.commit()
        assert issued.level_id == new.id
    duplicate = await client.post("/catalog/levels/new", data=valid, follow_redirects=False)
    assert duplicate.status_code == 303
    assert len(await levels_of(session_factory, "nutrition")) == len(before) + 1


async def test_level_creation_audit_concurrency_and_seed_idempotency(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    data_a = await new_level_form_data(client, csrf, "sleep", request_key="a" * 32, title="Сон QA A")
    data_b = await new_level_form_data(client, csrf, "sleep", request_key="b" * 32, title="Сон QA B")
    responses = await asyncio.gather(
        client.post("/catalog/levels/new", data=data_a, follow_redirects=False),
        client.post("/catalog/levels/new", data=data_b, follow_redirects=False),
    )
    assert all(response.status_code == 303 for response in responses)
    levels = await levels_of(session_factory, "sleep")
    created = [level for level in levels if level.title in {"Сон QA A", "Сон QA B"}]
    assert len(created) == 2
    assert sorted(level.position for level in created) == [levels[-3].position + 1, levels[-3].position + 2]
    async with session_factory() as session:
        from natrium.models import AdminAuditEvent
        events = list((await session.scalars(select(AdminAuditEvent).where(
            AdminAuditEvent.action == "catalog.level.create",
            AdminAuditEvent.object_key.in_([str(level.id) for level in created]),
        ))).all())
        assert len(events) == 2
        before_seed = {level.id: level.position for level in created}
    # Repeating either request key is idempotent, and seed synchronization preserves custom rows.
    assert (await client.post("/catalog/levels/new", data=data_a, follow_redirects=False)).status_code == 303
    from natrium.services.catalog import seed_catalog
    async with session_factory() as session:
        await seed_catalog(session)
        await session.commit()
    assert {level.id: level.position for level in await levels_of(session_factory, "sleep") if level.id in before_seed} == before_seed
    assert len([level for level in await levels_of(session_factory, "sleep") if level.title in {"Сон QA A", "Сон QA B"}]) == 2


# --- 7. позиция уровня задаётся сервером ------------------------------------------------------------------------

async def levels_of(session_factory, direction: str) -> list[Level]:
    async with session_factory() as s:
        return list((await s.scalars(select(Level).where(Level.direction_code == direction)
                                     .order_by(Level.position))).all())


async def test_level_position_is_immutable_and_reorder_is_list_controlled(world, client, session_factory):
    await setup(world, {})
    csrf = await login(client)
    one, two = (await levels_of(session_factory, "nutrition"))[:2]
    page = (await client.get("/catalog/levels?direction=nutrition")).text
    assert 'name="expected_position"' not in page
    assert 'name="target_position"' not in page
    assert 'data-level-reorder data-direction="nutrition"' in page
    before = {lv.id: lv.position for lv in await levels_of(session_factory, "nutrition")}
    form_data = await level_form_data(client, one, csrf, title="Изменённое название")
    form_data.update(position=str(two.position), tier="advanced", key="nutrition.forged")
    response = await client.post(f"/catalog/levels/{one.id}", data=form_data)
    assert response.status_code == 303
    after = await levels_of(session_factory, "nutrition")
    assert {lv.id: lv.position for lv in after} == before
    assert (await get_level(world, "nutrition.protein")).key == "nutrition.protein"


# --- 5–6, 8. материалы, челленджи, тексты -----------------------------------------------------------------------

async def test_content_over_http(world, client, session_factory):
    await setup(world, None)
    csrf = await login(client)
    async with session_factory() as s:
        post = await s.scalar(select(ContentItem).where(ContentItem.source_type == "telegram_post").limit(1))
    page = (await client.get(f"/catalog/content/{post.id}")).text
    stamp = STAMP_RE.search(page).group(1)
    base = {"csrf_token": csrf, "updated_at": stamp, "title": "Новое название", "body": "", "status": "ready",
            "url": "https://t.me/natriumcf/321", "position": str(post.position)}
    for bad_url in ("javascript:alert(1)", "ftp://x", "t.me/x", "https://t.me/natriumcf/abc"):
        r = await client.post(f"/catalog/content/{post.id}", data={**base, "url": bad_url})
        assert r.status_code == 422 and "field-error" in r.text
    async with session_factory() as s:
        assert (await s.get(ContentItem, post.id)).title == post.title
    r = await client.post(f"/catalog/content/{post.id}", data=base)
    assert r.status_code == 303 and "saved=1" in r.headers["location"]
    async with session_factory() as s:
        saved = await s.get(ContentItem, post.id)
        assert (saved.title, saved.url) == ("Новое название", "https://t.me/natriumcf/321")
    # устаревшая форма с другими значениями — 409
    r = await client.post(f"/catalog/content/{post.id}", data={**base, "title": "Ещё одно"})
    assert r.status_code == 409
    # фильтры списка
    assert "Новое название" in (await client.get("/catalog/content?topic=" + post.topic)).text
    assert "Материалов по такому фильтру нет" in (await client.get("/catalog/content?level=99999")).text


async def test_challenge_and_text_over_http(world, client, session_factory):
    await setup(world, None)
    csrf = await login(client)
    async with session_factory() as s:
        ch = await s.scalar(select(MiniChallenge).order_by(MiniChallenge.position).limit(1))
        row = await s.get(BotText, "checklist.none_open")
    page = (await client.get(f"/catalog/challenges/{ch.id}")).text
    stamp = STAMP_RE.search(page).group(1)
    r = await client.post(f"/catalog/challenges/{ch.id}", data={"csrf_token": csrf, "updated_at": stamp, "text": ""})
    assert r.status_code == 422
    r = await client.post(f"/catalog/challenges/{ch.id}", data={"csrf_token": csrf, "updated_at": stamp,
                                                                "text": "Новый челлендж"})
    assert r.status_code == 303
    async with session_factory() as s:
        assert (await s.get(MiniChallenge, ch.id)).text == "Новый челлендж"
    assert "Новый челлендж" in (await client.get("/catalog/challenges")).text

    # шаблон сообщения
    page = (await client.get("/catalog/texts/checklist.none_open")).text
    stamp = STAMP_RE.search(page).group(1)
    for bad in ("Привет {unknown}", "<script>alert(1)</script>", "<b>не закрыт", "Скобка {"):
        r = await client.post("/catalog/texts/checklist.none_open", data={"csrf_token": csrf, "updated_at": stamp, "body": bad})
        assert r.status_code == 422 and "field-error" in r.text
    async with session_factory() as s:
        assert (await s.get(BotText, "checklist.none_open")).body == row.body
    r = await client.post("/catalog/texts/checklist.none_open", data={"csrf_token": csrf, "updated_at": stamp,
                                                              "body": "Пока заданий нет 🌱"})
    assert r.status_code == 303
    async with session_factory() as s:
        assert await text(s, "checklist.none_open") == "Пока заданий нет 🌱"  # бот видит сразу
    r = await client.post("/catalog/texts/checklist.none_open", data={"csrf_token": csrf, "updated_at": stamp, "body": "Иначе"})
    assert r.status_code == 409
    found = (await client.get("/catalog/texts?q=checklist.none_open")).text
    assert "checklist.none_open" in found and "Пока заданий нет" in found
    assert "checklist.none_open" in (await client.get("/catalog/texts?prefix=checklist")).text
    assert (await client.get("/catalog")).headers["location"] == "/catalog/levels"


# --- 9. без входа ------------------------------------------------------------------------------------------------

async def test_unauthenticated_pages_redirect_and_leak_nothing(world, client, session_factory):
    uid = await setup(world, None)
    async with session_factory() as s:
        await s.execute(update(TelegramUser).where(TelegramUser.id == uid).values(first_name="СекретноеИмя"))
        await s.commit()
        level = await s.scalar(select(Level).limit(1))
        item = await s.scalar(select(ContentItem).limit(1))
        ch = await s.scalar(select(MiniChallenge).limit(1))
    tg = str((await get_level_user(session_factory, uid)).telegram_id)
    gets = [f"/users/{uid}", "/users", "/catalog", "/catalog/levels", f"/catalog/levels/{level.id}?direction={level.direction_code}", "/catalog/content",
            f"/catalog/content/{item.id}", "/catalog/challenges", f"/catalog/challenges/{ch.id}", "/catalog/texts",
            "/catalog/texts/checklist.none_open", "/surveys", "/surveys?stage=1", f"/users/{uid}/demo"]
    for path in gets:
        r = await client.get(path)
        assert r.status_code in (303, 404), path
        if r.status_code == 303:
            assert r.headers["location"].startswith("/login"), path
        assert "СекретноеИмя" not in r.text and tg not in r.text
    before = (await get_level(world, "nutrition.vegetables")).title
    posts = [f"/users/{uid}/access", f"/users/{uid}/demo-flag", f"/catalog/levels/{level.id}",
             "/catalog/levels/new",
             "/catalog/levels/new",
             f"/catalog/content/{item.id}", f"/catalog/challenges/{ch.id}",
             "/catalog/texts/checklist.none_open"]
    for path in posts:
        r = await client.post(path, data={"csrf_token": "x", "title": "Взлом", "body": "Взлом", "text": "Взлом",
                                          "value": "1", "request_key": "k" * 20})
        assert r.status_code == 401, path
    assert (await get_level(world, "nutrition.vegetables")).title == before
    assert await count(session_factory, AccessPeriod) == 1  # только выданный фабрикой
    async with session_factory() as s:
        assert (await s.get(TelegramUser, uid)).is_demo is False


async def get_level_user(session_factory, uid: int) -> TelegramUser:
    async with session_factory() as s:
        return await s.get(TelegramUser, uid)


async def test_csrf_is_required_on_every_post(world, client, session_factory):
    uid = await setup(world, None)
    csrf = await login(client)
    async with session_factory() as s:
        level = await s.scalar(select(Level).limit(1))
        item = await s.scalar(select(ContentItem).limit(1))
        ch = await s.scalar(select(MiniChallenge).limit(1))
    posts = [f"/users/{uid}/access", f"/users/{uid}/demo-flag", f"/catalog/levels/{level.id}",
             f"/catalog/content/{item.id}", f"/catalog/challenges/{ch.id}",
             "/catalog/texts/checklist.none_open"]
    for path in posts:
        assert (await client.post(path, data={"value": "1", "title": "x"})).status_code == 403, path
        assert (await client.post(path, data={"csrf_token": csrf + "x", "value": "1"})).status_code == 403, path
    async with session_factory() as s:
        assert (await s.get(TelegramUser, uid)).is_demo is False


# --- 11. экранирование ------------------------------------------------------------------------------------------

async def test_html_is_escaped_in_card_list_and_catalog(world, client, session_factory):
    uid = await setup(world, None)
    evil = "<script>alert(1)</script>"
    async with session_factory() as s:
        await s.execute(update(TelegramUser).where(TelegramUser.id == uid).values(first_name=evil))
        await s.execute(update(Level).where(Level.key == "nutrition.vegetables").values(title=evil))
        await s.execute(update(BotText).where(BotText.key == "checklist.none_open").values(body=evil))
        await s.execute(update(MiniChallenge).where(MiniChallenge.position == 1).values(text=evil))
        await s.execute(update(ContentItem).where(ContentItem.source_type == "telegram_post").values(title=evil))
        await s.commit()
    await login(client)
    level = await get_level(world, "nutrition.vegetables")
    for path in (f"/users/{uid}", "/users", "/catalog/levels", f"/catalog/levels/{level.id}?direction=nutrition", "/catalog/content",
                 "/catalog/challenges", "/catalog/texts", "/catalog/texts/checklist.none_open", "/surveys"):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert "<script>alert" not in r.text, path
    assert "&lt;script&gt;" in (await client.get(f"/users/{uid}")).text
    assert "&lt;script&gt;" in (await client.get(f"/catalog/levels?direction=nutrition")).text
