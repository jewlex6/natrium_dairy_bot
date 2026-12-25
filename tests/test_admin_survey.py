"""Конструктор опроса в админке: права, сохранение формы, ошибки, конфликт, предпросмотр без записи в базу."""

import html
import json
import re
from contextlib import aclosing

import httpx
import pytest
from sqlalchemy import func, select

from natrium.models import (
    AdminAuditEvent, Survey, SurveyAnswer, SurveyOption, SurveyQuestion, SurveySettings, TelegramUser, UserEvent,
)
from natrium.services.admins import create_admin
from natrium.services.habit_actions import Screen
from natrium.services.survey import load_form
from tests.factories import create_user, db_all
from tests.test_admin_web import CSRF_RE, PASSWORD, app, client, login  # noqa: F401
from tests.test_habit_api import authorization, habit_client, screen_get  # noqa: F401
from tests.test_survey_form import edit, open_survey, payload

DATA_RE = re.compile(r'<script type="application/json" id="survey-editor-data">(.*?)</script>', re.S)
STAMP_RE = re.compile(r'name="updated_at" value="([^"]+)"')
URL = "/surveys/questions"
NASTY = """<b>жирный</b> "кавычки" 'ещё' </script><script>alert(1)</script>"""


def page_data(response) -> dict:
    return json.loads(DATA_RE.search(response.text).group(1))


async def current(world) -> dict:
    async with world.session_factory() as s:
        return payload(await load_form(s))


async def post(client, csrf: str, state: dict, *, path: str = URL, **over):
    data = {"csrf_token": csrf, "state": json.dumps(state), **over}
    if path == URL and "updated_at" not in data:
        data["updated_at"] = STAMP_RE.search((await client.get(URL)).text).group(1)
    return await client.post(path, data=data)


async def preview(client, csrf: str, state: dict, selected: int = 0):
    return await post(client, csrf, state, path=f"{URL}/preview", selected=str(selected))


async def database(session_factory) -> list:
    async with session_factory() as s:
        rows = []
        for model in (SurveyQuestion, SurveyOption, SurveySettings, Survey, SurveyAnswer, TelegramUser,
                      AdminAuditEvent, UserEvent):
            rows.append([tuple(row) for row in await s.execute(select(model.__table__).order_by(
                *model.__table__.primary_key.columns))])
        return rows


async def sign_in(app, session_factory, role: str):
    async with session_factory() as s:
        await create_admin(s, role, PASSWORD, role=role)
        await s.commit()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    token = CSRF_RE.search((await client.get("/login")).text).group(1)
    await client.post("/login", data={"username": role, "password": PASSWORD, "csrf_token": token})
    page = await client.get(URL)
    return client, page


def home_cards(screen: dict) -> list[dict]:
    return [card["view"] for card in screen["cards"] if card.get("view", {}).get("type") == "survey"]


# --- права и CSRF ---------------------------------------------------------------------------------------------

async def test_roles_read_but_only_catalog_writers_save(world, app, client, session_factory):
    assert (await client.get(URL)).status_code == 303  # без входа
    assert (await client.post(URL, data={})).status_code == 401
    assert (await client.post(f"{URL}/preview", data={})).status_code == 401
    state = await current(world)
    state["questions"][0]["text"] = "Другой вопрос"

    support, page = await sign_in(app, session_factory, "support")
    async with aclosing(support):
        assert page.status_code == 200 and "Только просмотр" in page.text
        assert 'data-write="0"' in page.text and "data-add-question" not in page.text.split("<script")[0]
        assert "catalog/texts?section" not in page.text
        csrf = CSRF_RE.search(page.text).group(1)
        before = await database(session_factory)
        response = await support.post(URL, data={"csrf_token": csrf, "state": json.dumps(state),
                                                 "updated_at": STAMP_RE.search(page.text).group(1)})
        assert response.status_code == 403
        assert (await preview(support, csrf, state)).status_code == 200
        assert await database(session_factory) == before

    editor, page = await sign_in(app, session_factory, "catalog_editor")
    async with aclosing(editor):
        assert page.status_code == 200 and "data-add-question" in page.text
        assert f'href="{URL}"' in page.text and 'href="/surveys">Ответы' not in page.text
        response = await post(editor, CSRF_RE.search(page.text).group(1), state)
        assert response.status_code == 303
    assert (await current(world))["questions"][0]["text"] == "Другой вопрос"


async def test_csrf_is_required(world, client, session_factory):
    await login(client)
    state = await current(world)
    state["questions"].pop()
    before = await database(session_factory)
    for path in (URL, f"{URL}/preview"):
        response = await client.post(path, data={"state": json.dumps(state), "csrf_token": "чужой"})
        assert response.status_code == 403
    assert await database(session_factory) == before


async def test_tabs_on_both_pages_and_texts_link(world, client):
    await login(client)
    assert f'href="{URL}">Вопросы' in (await client.get("/surveys")).text
    page = (await client.get(URL)).text
    assert 'href="/surveys">Ответы' in page and 'href="/catalog/texts?section=survey_chat"' in page
    assert "включи JavaScript" in page and "Как прошёл этап?" in page  # вопросы видны и без JS


# --- сохранение -----------------------------------------------------------------------------------------------

async def test_save_text_order_new_items_and_audit(world, client, session_factory):
    csrf = await login(client)
    state = await current(world)
    first, second = state["questions"][0], state["questions"][1]
    first["text"] = "  Как дела?  "
    first["options"].reverse()
    first["options"].append({"id": None, "label": "Иначе", "offers_trainer": True})
    state["questions"][0], state["questions"][1] = second, first
    state["questions"].append({"id": None, "text": "Новый?", "options": [
        {"id": None, "label": "Да", "offers_trainer": False}, {"id": None, "label": "Нет", "offers_trainer": False}]})
    state["show_in_app"] = True

    response = await post(client, csrf, state)
    assert response.status_code == 303 and response.headers["location"] == f"{URL}?saved=1"
    assert "Сохранено." in (await client.get(response.headers["location"])).text
    saved = await current(world)
    assert [q["text"] for q in saved["questions"]] == [
        second["text"], "Как дела?", state["questions"][2]["text"], state["questions"][3]["text"], "Новый?"]
    assert [o["label"] for o in saved["questions"][1]["options"]] == ["Было тяжело", "Нормально", "Отлично", "Иначе"]
    assert saved["show_in_app"] is True
    assert [e.action for e in await db_all(world, AdminAuditEvent)] == ["catalog.survey.update"]

    again = await post(client, csrf, saved)
    assert again.headers["location"] == f"{URL}?saved=0"
    assert len(await db_all(world, AdminAuditEvent)) == 1


async def test_removed_question_keeps_old_answers(world, client, session_factory):
    uid = await create_user(world)
    survey_id = await open_survey(world, uid)
    async with session_factory() as s:
        s.add(SurveyAnswer(survey_id=survey_id, user_id=uid, question_key="mood", answer="ok",
                           question_text="Как прошёл этап?", answer_text="Нормально", answered_at=world.clock.now()))
        await s.commit()
    csrf = await login(client)
    data = page_data(await client.get(URL))
    mood = str(data["saved"]["questions"][0]["id"])
    assert data["answered"][mood] == 1 and data["open"] == 1

    state = await current(world)
    state["questions"].pop(0)
    assert (await post(client, csrf, state)).status_code == 303
    assert len((await current(world))["questions"]) == 3
    assert len(await db_all(world, SurveyAnswer)) == 1
    answers = (await client.get("/surveys")).text
    assert "Как прошёл этап?" in answers and "Нормально" in answers


async def test_errors_point_to_fields_and_keep_input(world, client, session_factory):
    csrf = await login(client)
    state = await current(world)
    state["questions"][0]["text"] = ""
    state["questions"][1]["options"][1]["label"] = state["questions"][1]["options"][0]["label"]
    state["questions"][2]["options"] = state["questions"][2]["options"][:1]
    before = await database(session_factory)
    response = await post(client, csrf, state)
    assert response.status_code == 422
    data = page_data(response)
    assert set(data["errors"]) == {"questions.0.text", "questions.1.options.1.label", "questions.2.options"}
    assert data["state"]["questions"][1]["options"][1]["label"] == state["questions"][1]["options"][0]["label"]
    assert "data-catalog-unsaved" in response.text and "Не сохранено" in response.text
    assert await database(session_factory) == before


@pytest.mark.parametrize("raw", ["", "не JSON", "[]", "[" * 100_000, '{"questions": "x"}'])
async def test_broken_state_is_a_422_not_a_500(world, client, raw):
    csrf = await login(client)
    stamp = STAMP_RE.search((await client.get(URL)).text).group(1)
    response = await client.post(URL, data={"csrf_token": csrf, "state": raw, "updated_at": stamp})
    assert response.status_code == 422
    response = await client.post(f"{URL}/preview", data={"csrf_token": csrf, "state": raw, "selected": "x"})
    assert response.status_code == 422


async def test_conflict_keeps_input_and_second_save_writes_it(world, client):
    csrf = await login(client)
    stale = STAMP_RE.search((await client.get(URL)).text).group(1)
    mine = await current(world)
    mine["questions"][0]["text"] = "Моя версия"

    # В другом окне убрали вопрос и вариант, которые есть в моей форме.
    def other(data):
        data["questions"].pop(1)
        data["questions"][0]["options"].pop()

    await edit(world, other)
    response = await post(client, csrf, mine, updated_at=stale)
    assert response.status_code == 409 and "в другом окне" in response.text
    state = page_data(response)["state"]
    assert state["questions"][0]["text"] == "Моя версия"
    assert state["questions"][1]["id"] is None and state["questions"][0]["options"][-1]["id"] is None
    assert len((await current(world))["questions"]) == 3

    response = await post(client, csrf, state, updated_at=STAMP_RE.search(response.text).group(1))
    assert response.status_code == 303
    saved = await current(world)
    assert [q["text"] for q in saved["questions"]] == [q["text"] for q in mine["questions"]]
    assert len(saved["questions"][0]["options"]) == len(mine["questions"][0]["options"])


# --- предпросмотр ---------------------------------------------------------------------------------------------

async def test_preview_shows_draft_and_writes_nothing(world, client, session_factory):
    csrf = await login(client)
    state = await current(world)
    state["questions"][1]["text"] = "Черновой вопрос"
    state["questions"][1]["options"][0]["label"] = "Черновой вариант"
    state["questions"].insert(0, {"id": None, "text": "Самый первый", "options": [
        {"id": None, "label": "А", "offers_trainer": False}, {"id": None, "label": "Б", "offers_trainer": True}]})
    before = await database(session_factory)

    response = await preview(client, csrf, state, selected=2)
    assert response.status_code == 200, response.text
    body = response.json()
    for screen in body["screens"].values():
        Screen.model_validate(screen)
        assert screen["page"] == "home"
    question = home_cards(body["screens"]["question"])[0]
    assert question == body["screens"]["question"]["cards"][0]["view"]  # первая карточка главной
    assert question["text"] == "Черновой вопрос" and question["step"] == "Вопрос 3 из 5"
    assert question["options"][0]["label"] == "Черновой вариант"
    assert "Черновой вопрос" in body["chat"]["question"]["text"] and "вопрос 3 из 5" in body["chat"]["question"]["text"]
    assert body["chat"]["question"]["buttons"][0] == "Черновой вариант"

    done = home_cards(body["screens"]["done"])[0]
    assert done.get("step") is None and "Спасибо за ответы" in done["text"]
    assert "Поддержка тренера" in body["chat"]["done"]["text"]
    assert body["chat"]["done"]["buttons"] == []
    assert await database(session_factory) == before

    # Номер за пределами списка не роняет предпросмотр.
    last = (await preview(client, csrf, state, selected=99)).json()
    assert home_cards(last["screens"]["question"])[0]["step"] == "Вопрос 5 из 5"


async def test_preview_reports_field_errors(world, client):
    csrf = await login(client)
    state = await current(world)
    state["questions"][0]["options"][0]["label"] = ""
    response = await preview(client, csrf, state)
    assert response.status_code == 422
    assert set(response.json()["errors"]) == {"questions.0.options.0.label"}
    state = await current(world)
    state["questions"][0]["id"] = 9999
    response = await preview(client, csrf, state)
    assert response.status_code == 422 and "questions.0.text" in response.json()["errors"]


async def test_disabled_survey_is_hidden_from_students_but_previewed(
    world, client, habit_client, session_factory, clock,
):
    uid = await create_user(world)
    await open_survey(world, uid)
    await edit(world, lambda d: d.update(show_in_app=True))
    headers = authorization(777, clock.now())
    assert home_cards(await screen_get(habit_client, headers, page="home"))

    csrf = await login(client)
    state = await current(world)
    state["enabled"] = False
    assert (await post(client, csrf, state)).status_code == 303
    assert not home_cards(await screen_get(habit_client, headers, page="home"))
    assert page_data(await client.get(URL))["saved"]["show_in_app"] is True

    body = (await preview(client, csrf, state)).json()
    assert home_cards(body["screens"]["question"]) and body["chat"]["question"]
    assert (await current(world))["enabled"] is False


async def test_empty_disabled_survey(world, client):
    csrf = await login(client)
    state = {"enabled": False, "show_in_app": False, "questions": []}
    assert (await post(client, csrf, state)).status_code == 303
    body = (await preview(client, csrf, state)).json()
    assert body["chat"] == {"question": None, "done": None}
    assert not home_cards(body["screens"]["question"])


async def test_markup_in_texts_stays_text(world, client, session_factory):
    csrf = await login(client)
    state = await current(world)
    state["questions"][0]["text"] = NASTY
    state["questions"][0]["options"][0]["label"] = '</script>"<b>'
    body = (await preview(client, csrf, state)).json()
    question = home_cards(body["screens"]["question"])[0]
    assert question["text"] == NASTY and question["options"][0]["label"] == '</script>"<b>'
    chat = body["chat"]["question"]["text"]
    assert "<script>" not in chat and "&lt;/script&gt;" in chat and NASTY in html.unescape(chat)

    assert (await post(client, csrf, state)).status_code == 303
    page = await client.get(URL)
    assert "<script>alert(1)</script>" not in page.text and "<b>жирный</b>" not in page.text
    assert page_data(page)["saved"]["questions"][0]["text"] == NASTY
    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(Survey)) == 0
