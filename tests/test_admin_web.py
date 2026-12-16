"""Админка, фаза B: страницы и формы по HTTP (ученики, карточка, каталог, опросы, доступ без входа, экранирование)."""

import re
from datetime import time, timedelta

import httpx
import pytest
from sqlalchemy import func, select, update

from natrium.admin.app import create_app
from natrium.bot.menu_screens import build_tasks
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
from natrium.services.admins import create_admin
from natrium.services.schedule import MORNING
from natrium.services.texts import text
from tests.factories import slot_of
from tests.test_admin_catalog import TEXT_FIELDS, assignment_of, form, get_level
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
    page = await client.get(f"/catalog/levels/{level.id}")
    assert page.status_code == 200
    return {**form(level, **over), "csrf_token": csrf, "updated_at": STAMP_RE.search(page.text).group(1)}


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
        body, _ = await build_tasks(s, uid, world.clock.now(), world.settings)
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
    assert level.difficulty == 2
    page = (await client.get(f"/catalog/levels/{level.id}")).text
    assert '<select name="difficulty">' in page and '<option value="2" selected>2 · Рабочий вес</option>' in page
    assert '<option value="5">5 · Нереально</option>' in page
    data = await level_form_data(client, level, csrf, difficulty="4")
    saved = await client.post(f"/catalog/levels/{level.id}", data=data)
    assert saved.status_code == 303
    level = await get_level(world, "nutrition.protein")
    assert level.difficulty == 4
    assert "сложность 4" in (await client.get(f"/catalog/levels?direction=nutrition")).text
    bad = await level_form_data(client, level, csrf, difficulty="9")
    rejected = await client.post(f"/catalog/levels/{level.id}", data=bad)
    assert rejected.status_code == 422 and "Сложность: нужно число от 1 до 5" in rejected.text
    assert (await get_level(world, "nutrition.protein")).difficulty == 4


# --- 7. порядок уровней -----------------------------------------------------------------------------------------

async def levels_of(session_factory, direction: str) -> list[Level]:
    async with session_factory() as s:
        return list((await s.scalars(select(Level).where(Level.direction_code == direction)
                                     .order_by(Level.position))).all())


async def test_move_levels_over_http(world, client, session_factory):
    await setup(world, {})  # назначений нет
    csrf = await login(client)
    one, two = (await levels_of(session_factory, "nutrition"))[:2]
    page = (await client.get("/catalog/levels?direction=nutrition")).text
    assert f'name="expected_position" value="{one.position}"' in page and "↓" in page
    data = {"csrf_token": csrf, "target_position": two.position, "expected_position": one.position,
            "direction": "nutrition", "readiness": "all"}
    r = await client.post(f"/catalog/levels/{one.id}/move", data=data)
    assert r.status_code == 303 and f"moved={one.id}" in r.headers["location"]
    now_one, now_two = (await levels_of(session_factory, "nutrition"))[:2]
    assert (now_one.id, now_two.id) == (two.id, one.id)
    # повтор той же формы не сдвигает второй раз
    r = await client.post(f"/catalog/levels/{one.id}/move", data=data)
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert [x.id for x in (await levels_of(session_factory, "nutrition"))[:2]] == [two.id, one.id]
    # через границу main/advanced — отказ
    levels = await levels_of(session_factory, "nutrition")
    last_main = next(x for x in levels if x.position == 6)
    first_adv = next(x for x in levels if x.position == 7)
    r = await client.post(f"/catalog/levels/{last_main.id}/move", data={
        **data, "target_position": 7, "expected_position": 6})
    assert "error=" in r.headers["location"]
    assert {x.id: x.position for x in await levels_of(session_factory, "nutrition")}[first_adv.id] == 7
    # без CSRF — 403
    bad = {k: v for k, v in data.items() if k != "csrf_token"}
    assert (await client.post(f"/catalog/levels/{one.id}/move", data=bad)).status_code == 403


async def test_move_refused_for_assigned_level(world, client, session_factory):
    await setup(world, None)  # у овощей есть назначение
    csrf = await login(client)
    veg = await get_level(world, "nutrition.vegetables")
    r = await client.post(f"/catalog/levels/{veg.id}/move", data={
        "csrf_token": csrf, "target_position": veg.position + 1, "expected_position": veg.position})
    assert "error=" in r.headers["location"]
    assert "Порядок можно менять только у уровней, которые ещё никому не назначены" in (
        await client.get(r.headers["location"])).text
    assert (await get_level(world, "nutrition.vegetables")).position == veg.position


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
        row = await s.get(BotText, "tasks.empty")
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
    page = (await client.get("/catalog/texts/tasks.empty")).text
    stamp = STAMP_RE.search(page).group(1)
    for bad in ("Привет {unknown}", "<script>alert(1)</script>", "<b>не закрыт", "Скобка {"):
        r = await client.post("/catalog/texts/tasks.empty", data={"csrf_token": csrf, "updated_at": stamp, "body": bad})
        assert r.status_code == 422 and "field-error" in r.text
    async with session_factory() as s:
        assert (await s.get(BotText, "tasks.empty")).body == row.body
    r = await client.post("/catalog/texts/tasks.empty", data={"csrf_token": csrf, "updated_at": stamp,
                                                              "body": "Пока заданий нет 🌱"})
    assert r.status_code == 303
    async with session_factory() as s:
        assert await text(s, "tasks.empty") == "Пока заданий нет 🌱"  # бот видит сразу
    r = await client.post("/catalog/texts/tasks.empty", data={"csrf_token": csrf, "updated_at": stamp, "body": "Иначе"})
    assert r.status_code == 409
    found = (await client.get("/catalog/texts?q=tasks.empty")).text
    assert "tasks.empty" in found and "Пока заданий нет" in found
    assert "tasks.empty" in (await client.get("/catalog/texts?prefix=tasks")).text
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
    gets = [f"/users/{uid}", "/users", "/catalog", "/catalog/levels", f"/catalog/levels/{level.id}", "/catalog/content",
            f"/catalog/content/{item.id}", "/catalog/challenges", f"/catalog/challenges/{ch.id}", "/catalog/texts",
            "/catalog/texts/tasks.empty", "/surveys", "/surveys?stage=1", f"/users/{uid}/demo"]
    for path in gets:
        r = await client.get(path)
        assert r.status_code in (303, 404), path
        if r.status_code == 303:
            assert r.headers["location"].startswith("/login"), path
        assert "СекретноеИмя" not in r.text and tg not in r.text
    before = (await get_level(world, "nutrition.vegetables")).title
    posts = [f"/users/{uid}/access", f"/users/{uid}/demo-flag", f"/catalog/levels/{level.id}",
             f"/catalog/levels/{level.id}/move", f"/catalog/content/{item.id}", f"/catalog/challenges/{ch.id}",
             "/catalog/texts/tasks.empty"]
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
             f"/catalog/levels/{level.id}/move", f"/catalog/content/{item.id}", f"/catalog/challenges/{ch.id}",
             "/catalog/texts/tasks.empty"]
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
        await s.execute(update(BotText).where(BotText.key == "tasks.empty").values(body=evil))
        await s.execute(update(MiniChallenge).where(MiniChallenge.position == 1).values(text=evil))
        await s.execute(update(ContentItem).where(ContentItem.source_type == "telegram_post").values(title=evil))
        await s.commit()
    await login(client)
    for path in (f"/users/{uid}", "/users", "/catalog/levels", "/catalog/levels/1", "/catalog/content",
                 "/catalog/challenges", "/catalog/texts", "/catalog/texts/tasks.empty", "/surveys"):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert "<script>alert" not in r.text, path
    assert "&lt;script&gt;" in (await client.get(f"/users/{uid}")).text
    assert "&lt;script&gt;" in (await client.get("/catalog/levels")).text
