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
    Checklist,
    ContentItem,
    Level,
    LevelChallenge,
    Survey,
    SurveyAnswer,
    TelegramUser, PointsLedger,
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


# --- 2. список и профиль (выдача и снятие доступа — в test_admin_access_stage16) ---------------------------------

async def profile(client, uid: int, section: str = "weeks", extra: str = "") -> str:
    page = await client.get(f"/users/{uid}?section={section}{extra}")
    assert page.status_code == 200
    return page.text


async def test_list_tabs_counters_and_search(world, client):
    uid = await setup(world, None)
    await login(client)
    page = (await client.get("/users")).text
    assert '<details class="mobile-nav">' in page and "<summary>Меню</summary>" in page
    assert '<a href="/users" aria-current="page">Пользователи</a>' in page
    assert "Имя, @username или Telegram ID" in page and f'id="user-{uid}"' not in page
    assert "Пользователи <b>0</b>" in page and "Ученики <b>1</b>" in page and "Истёк доступ <b>0</b>" in page
    students = (await client.get("/users?tab=students&q=anya")).text
    assert f'id="user-{uid}"' in students and f'href="/users/{uid}?q=anya">Профиль</a>' in students and "@anya_test" in students
    assert 'href="/users?tab=expired&amp;q=anya"' in students  # поиск сохраняется между вкладками
    assert (await client.get("/users?tab=bogus")).status_code == 200


async def test_empty_tabs_and_missing_person(client):
    await login(client)
    for path, message in (
        ("/users", "Здесь появятся люди, которые открыли бота"),
        ("/users?tab=students", "Здесь появятся ученики"),
        ("/users?tab=expired", "Здесь появятся те, у кого закончился срок"),
        ("/users?q=synthetic", "В этой вкладке никого не нашли по запросу «synthetic»."),
    ):
        page = await client.get(path)
        assert page.status_code == 200 and f'<p class="pp-empty">{message}' in page.text, path
        assert 'class="lv-list pp-list"' not in page.text

    missing = await client.get("/users/987654")
    assert missing.status_code == 404
    assert '<p class="alert error" role="alert">' in missing.text


@pytest.mark.parametrize("lost,shown,count", [
    (1, "Из-за сбоя не учтён день: ", "заполнено</span> 2 из 6"), (3, "Из-за сбоя не учтены дни: ", "заполнено</span> 2 из 4"),
    (7, "Из-за сбоя не учтены дни: ", "не учтена: сбой"),
])
async def test_profile_shows_days_lost_to_outage(world, client, lost, shown, count):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 2, "sleep": 2, "activity": 2})
    async with world.session_factory() as s:
        days = (await s.scalars(select(Checklist).where(Checklist.user_id == uid, Checklist.program_week == 1)
                                .order_by(Checklist.report_date.desc()).limit(lost))).all()
        for cl in days:
            cl.excused_reason = "outage"
        await s.commit()
    await login(client)
    week = (await profile(client, uid)).split('id="week-1"')[1]
    note = ", ".join(f"{cl.report_date:%d.%m}" for cl in reversed(days))
    assert f"{shown}{note}</p>" in week and count in week.split("</summary>")[0]
    assert "из 0" not in week.split("</summary>")[0]


async def test_profile_blocks_and_week_results(world, client):
    uid = await setup(world, None)
    await play(world, uid, 1, {"nutrition": 6, "sleep": 5, "activity": 3})
    await play(world, uid, 2, {"nutrition": 2}, close=False, days=3)
    await login(client)
    page = await profile(client, uid)
    for block in ("Уровни по направлениям", "Как в боте", "Ученик с ", "Неделя 2 · этап 1 «Фундамент»",
                  "Заполнено дней", "Питание", "Условия заданий"):
        assert block in page, block
    assert "На этой неделе <strong>2 из 6</strong>" in page and "идёт" in page  # текущая неделя
    assert "<h3>7 дней</h3>" in page and "<h3>28 дней</h3>" in page and "<h3>30 дней</h3>" not in page
    weeks = page.split('<details class="pp-wk"')[1:]  # недели свёрнуты, в строке — номер, итог и заполнение
    assert [w.split(">")[0] for w in weeks] == [' id="week-2"', ' id="week-1"']
    assert "Неделя 1</h3>" in (line := weeks[1].split("</summary>")[0]) and "цели: " in line and "заполнено</span> 3 из 7" in line
    assert "pp-wk-grid" not in line
    assert "<b>6 из 6</b>" in page and "<b>5 из 6</b>" in page and "<b>3 из" in page
    assert "Демо" not in page and "Сценарии появятся" not in page
    assert (await profile(client, uid, "checklists")).count('<details class="pp-cl">') == 10
    assert "Ответов на опрос пока нет." in await profile(client, uid, "surveys")
    assert "Telegram ID" in await profile(client, uid, "more")
    assert "Начисления" in await profile(client, uid, "points")
    assert "Сейчас" in await profile(client, uid, "tasks")


async def test_profile_checklist_pagination_and_odd_params(world, client):
    uid = await setup(world, None)
    await play(world, uid, 1, {})
    await play(world, uid, 2, {})
    await play(world, uid, 3, {}, close=False, days=3)  # 17 чек-листов
    await login(client)
    page = await profile(client, uid, "checklists")
    assert page.count('<details class="pp-cl">') == 14 and "Страница 1 из 2" in page
    page2 = await profile(client, uid, "checklists", "&cl_page=2&weeks=1")
    assert page2.count('<details class="pp-cl">') == 3 and "Страница 2 из 2" in page2
    for query in ("cl_page=0", "cl_page=999", "weeks=0", "weeks=500", "cl_page=-4&weeks=-1"):
        for path in (f"/users/{uid}", f"/users/{uid}/profile"):
            assert (await client.get(f"{path}?{query}")).status_code == 200, query
    assert (await client.get("/users/987654/profile")).status_code == 404


async def test_profile_points_keep_whole_days_and_collapse_repeats(world, client, session_factory):
    uid = await setup(world, None)
    now = world.clock.now()
    async with session_factory() as s:
        for back in range(20):  # 20 дней по 4 начисления — больше прежних 60 записей
            day = (now - timedelta(days=back)).date()
            for n, (reason, points) in enumerate([("daily_done", 10)] * 3 + [("checklist_filled", 5)]):
                s.add(PointsLedger(user_id=uid, event_key=f"t:{back}:{n}", reason=reason, points=points,
                                   report_date=day, created_at=now - timedelta(days=back)))
        await s.commit()
    await login(client)
    page = await profile(client, uid, "points")
    days = page.split('<div class="pp-pday">')[1:]
    assert len(days) == 14  # последние 14 дней с начислениями
    for day in days:  # и самый старый из них целиком
        assert "×3 <span>+30</span>" in day and "<b>+35</b>" in day


async def test_profile_not_set_up_and_missing_direction_data(world, client, session_factory):
    uid = await setup(world, {}, onboarded=False)
    await login(client)
    page = await profile(client, uid)
    assert page.count("Настройка ещё не пройдена") == 1
    assert "Уровни появятся, когда ученик выберет задания в приложении." in page
    assert "Статистика появится после первых закрытых дней." in page
    assert "нет возможностей" not in page and "pp-wk-grid" not in page


async def test_profile_direction_without_data_after_closed_days(world, client):
    uid = await setup(world, {"nutrition.vegetables": {}})
    await play(world, uid, 1, {"nutrition": 6})
    await login(client)
    page = await profile(client, uid)
    assert "нет данных" in page and "нет возможностей" not in page
    assert "Статистика появится" not in page


async def test_profile_empty_states_and_surveys(world, client, session_factory):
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
    assert "Чек-листов ещё не было" in await profile(client, uid, "checklists")
    assert "отметок ещё не было" in await profile(client, uid, "more")
    page = await profile(client, uid, "surveys")
    assert "Как прошёл этап?" in page and "Отлично" in page and "Что было труднее всего?" in page
    assert "Ответов на опрос пока нет." not in page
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
    assert ("Сохранено. Это уже видит 1 ученик. "
            "Новая нагрузка начнёт действовать со следующей недели у 1 ученика.") in page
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
    assert r.status_code == 409 and "уровень изменили в другом окне" in r.text and "Моё «зачем»" in r.text
    changed = await get_level(world, "nutrition.vegetables")
    assert changed.why_text == "Чужое «зачем»"
    # форма получила свежую версию: повторное сохранение осознанно записывает свой ввод
    assert STAMP_RE.search(r.text).group(1) == changed.updated_at.isoformat()
    again = await client.post(f"/catalog/levels/{level.id}", data={**data, "updated_at": STAMP_RE.search(r.text).group(1)})
    assert again.status_code == 303
    assert (await get_level(world, "nutrition.vegetables")).why_text == "Моё «зачем»"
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
        post = await s.scalar(select(ContentItem).where(
            ContentItem.source_type == "telegram_post", ContentItem.level_id.is_not(None)).limit(1))
    url = f"/catalog/content/shelf/level-{post.level_id}/{post.id}"
    base = {"csrf_token": csrf, "updated_at": post.updated_at.isoformat(), "title": "Новое название", "body": "",
            "status": "ready", "url": "https://t.me/natriumcf/321", "role": post.role,
            "source_type": post.source_type}
    for bad_url in ("javascript:alert(1)", "ftp://x", "t.me/x", "https://t.me/natriumcf/abc"):
        r = await client.post(url, data={**base, "url": bad_url})
        assert r.status_code == 422 and "url" in r.json()["errors"]
    async with session_factory() as s:
        assert (await s.get(ContentItem, post.id)).title == post.title
    r = await client.post(url, data=base)
    assert r.status_code == 200 and r.json()["changed"]
    async with session_factory() as s:
        saved = await s.get(ContentItem, post.id)
        assert (saved.title, saved.url) == ("Новое название", "https://t.me/natriumcf/321")
    # устаревшая форма с другими значениями — 409
    r = await client.post(url, data={**base, "title": "Ещё одно"})
    assert r.status_code == 409
    assert "Новое название" in (await client.get(f"/catalog/content?shelf=level-{post.level_id}")).text

async def test_text_over_http(world, client, session_factory):
    await setup(world, None)
    csrf = await login(client)
    async with session_factory() as s:
        row = await s.get(BotText, "checklist.none_open")

    # тексты (подробно — tests/test_admin_texts.py): правка из раздела видна боту сразу
    page = (await client.get("/catalog/texts?section=checklist")).text
    stamp = re.search(r'name="stamp:checklist.none_open" value="([^"]+)"', page).group(1)
    r = await client.post("/catalog/texts?section=checklist", data={
        "csrf_token": csrf, "stamp:checklist.none_open": stamp, "orig:checklist.none_open": row.body,
        "body:checklist.none_open": "Пока заданий нет 🌱"})
    assert r.status_code == 303
    async with session_factory() as s:
        assert await text(s, "checklist.none_open") == "Пока заданий нет 🌱"
    assert (await client.get("/catalog")).headers["location"] == "/catalog/levels"


# --- 9. без входа ------------------------------------------------------------------------------------------------

async def test_unauthenticated_pages_redirect_and_leak_nothing(world, client, session_factory):
    uid = await setup(world, None)
    async with session_factory() as s:
        await s.execute(update(TelegramUser).where(TelegramUser.id == uid).values(first_name="СекретноеИмя"))
        await s.commit()
        level = await s.scalar(select(Level).limit(1))
        item = await s.scalar(select(ContentItem).limit(1))
    tg = str((await get_level_user(session_factory, uid)).telegram_id)
    gets = [f"/users/{uid}", "/users", "/catalog", "/catalog/levels", f"/catalog/levels/{level.id}?direction={level.direction_code}", "/catalog/content",
            f"/catalog/content/{item.id}", "/catalog/challenges", "/catalog/texts",
            "/catalog/texts?section=checklist", "/catalog/texts/checklist.none_open", "/surveys", "/surveys?stage=1", f"/users/{uid}/demo"]
    for path in gets:
        r = await client.get(path)
        assert r.status_code in (303, 404), path
        if r.status_code == 303:
            assert r.headers["location"].startswith("/login"), path
        assert "СекретноеИмя" not in r.text and tg not in r.text
    before = (await get_level(world, "nutrition.vegetables")).title
    posts = [f"/users/{uid}/student", f"/users/{uid}/demo-flag", f"/catalog/levels/{level.id}",
             "/catalog/levels/new",
             "/catalog/levels/new",
             f"/catalog/content/shelf/sleep/{item.id}", "/catalog/content/preview",
             "/catalog/challenges", "/catalog/challenges/preview",
             "/catalog/texts?section=checklist", "/catalog/texts/preview?section=checklist"]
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
    posts = [f"/users/{uid}/student", f"/users/{uid}/demo-flag", f"/catalog/levels/{level.id}",
             f"/catalog/content/shelf/sleep/{item.id}", "/catalog/content/preview",
             "/catalog/challenges", "/catalog/challenges/preview",
             "/catalog/texts?section=checklist", "/catalog/texts/preview?section=checklist"]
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
        await s.execute(update(LevelChallenge).where(LevelChallenge.week == 1).values(text=evil))
        await s.execute(update(ContentItem).where(ContentItem.source_type == "telegram_post").values(title=evil))
        await s.commit()
    await login(client)
    level = await get_level(world, "nutrition.vegetables")
    for path in (f"/users/{uid}", "/users?tab=students", "/catalog/levels", f"/catalog/levels/{level.id}?direction=nutrition", "/catalog/content",
                 f"/catalog/content?shelf=level-{level.id}", "/catalog/content?q=script", "/catalog/challenges", "/catalog/texts?section=checklist", "/catalog/texts?q=script", "/surveys"):
        r = await client.get(path)
        assert r.status_code == 200, path
        assert "<script>alert" not in r.text, path
    assert "&lt;script&gt;" in (await client.get(f"/users/{uid}")).text
    assert "&lt;script&gt;" in (await client.get(f"/catalog/levels?direction=nutrition")).text
