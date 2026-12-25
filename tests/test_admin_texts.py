"""Тексты по экранам в админке: разделы, группа правок, конфликт, права, поиск и предпросмотр без записи в базу."""

import html
import re
from contextlib import aclosing

import pytest
from sqlalchemy import select, update

from natrium.models import AdminAuditEvent, BotText, SurveySettings, TelegramUser
from natrium.seed.app_texts import DEFAULTS
from natrium.seed.text_sections import AFTER_ACTION, NOT_IN_SAMPLE, SECTIONS
from natrium.seed.texts_data import BOT_TEXTS
from tests.test_admin_survey import sign_in
from tests.test_admin_web import CSRF_RE, app, client, login  # noqa: F401

URL = "/catalog/texts"
SEED = {entry["key"]: entry["body"] for entry in BOT_TEXTS}
NASTY = """< 5 "кавычки" 😀 </script><script>alert(1)</script>"""


def section_url(section: str, path: str = URL) -> str:
    return f"{path}?section={section}"


async def bodies(session_factory, *keys: str) -> dict[str, str]:
    async with session_factory() as s:
        return dict((await s.execute(select(BotText.key, BotText.body).where(BotText.key.in_(keys)))).all())


def form_data(page: str) -> dict[str, str]:
    """Форма раздела такой, какой её отправил бы браузер без скрипта."""
    form = page.split("data-texts-form", 1)[1].split("</form>", 1)[0]
    data = {name: html.unescape(value) for name, value in re.findall(r'<input[^>]*name="([^"]+)" value="([^"]*)"', form)}
    data |= {name: html.unescape(value) for name, value in
             re.findall(r'<textarea[^>]*name="([^"]+)"[^>]*>\n(.*?)</textarea>', form, re.S)}
    return data


async def form_of(client, section: str) -> dict[str, str]:
    return form_data((await client.get(section_url(section))).text)


async def save(client, section: str, data: dict, **changes: str):
    return await client.post(section_url(section), data=data | {k.replace("__", "."): v for k, v in changes.items()})


async def preview(client, section: str, data: dict):
    return await client.post(section_url(section, f"{URL}/preview"), data=data)


def test_notes_point_at_app_keys():
    app_keys = {key for section in SECTIONS if section.group == "app" for key in section.keys}
    assert AFTER_ACTION <= app_keys and NOT_IN_SAMPLE <= app_keys
    assert not AFTER_ACTION & NOT_IN_SAMPLE


@pytest.mark.parametrize("section", SECTIONS, ids=lambda section: section.id)
async def test_every_section_opens_and_builds_all_views(world, client, section):
    await login(client)
    page = await client.get(section_url(section.id))
    assert page.status_code == 200
    assert all(f'data-field="{key}"' in page.text for key in section.keys)

    result = await preview(client, section.id, await form_of(client, section.id))
    assert result.status_code == 200, result.text
    if section.group == "app":
        screens = result.json()["screens"]
        assert set(screens) == {view.id for view in section.views if view.state is None}
        assert not [s for s in screens.values() if s["title"] == "Экран недоступен"]
    else:
        assert set(result.json()["chat"]) == set(section.keys) and not result.json()["errors"]


async def test_save_several_then_restore_factory(world, client, session_factory):
    csrf = await login(client)
    data = await form_of(client, "home")
    response = await save(client, "home", data, **{
        "body:app__home__checklist": "Мой день",
        "body:app__home__points:0": "балл", "body:app__home__points:1": "балла", "body:app__home__points:2": "баллов",
    })
    assert response.headers["location"] == "/catalog/texts?section=home&saved=2"
    assert await bodies(session_factory, "app.home.checklist", "app.home.points") == {
        "app.home.checklist": "Мой день", "app.home.points": "балл|балла|баллов"}
    page = (await client.get(response.headers["location"])).text
    assert "Сохранено: 2 текста." in page and 'title="Изменено: 2"' in page
    async with session_factory() as s:
        audit = (await s.execute(select(AdminAuditEvent.action, AdminAuditEvent.object_key))).all()
    assert sorted(audit) == [("catalog.text.update", "app.home.checklist"), ("catalog.text.update", "app.home.points")]

    # Ничего не менял — ничего и не записано, даже если форма открыта давно.
    assert (await save(client, "home", data, csrf_token=csrf)).headers["location"].endswith("saved=0")
    data = await form_of(client, "home")
    await save(client, "home", data, **{"body:app__home__checklist": SEED["app.home.checklist"]})
    assert (await bodies(session_factory, "app.home.checklist"))["app.home.checklist"] == DEFAULTS["app.home.checklist"]


async def test_errors_keep_input_and_write_nothing(world, client, session_factory):
    await login(client)
    data = await form_of(client, "home")
    response = await save(client, "home", data, **{
        "body:app__home__checklist": "Мой день", "body:app__home__week_stage": "Неделя {month}",
        "body:app__home__points:1": "",
    })
    assert response.status_code == 422
    assert "неизвестная подстановка {month}" in response.text and "нужны три формы" in response.text
    assert response.text.count('aria-invalid="true"') == 4  # поле и три формы числа
    kept = form_data(response.text)
    assert kept["body:app.home.checklist"] == "Мой день" and kept["body:app.home.week_stage"] == "Неделя {month}"
    assert await bodies(session_factory, "app.home.checklist") == {"app.home.checklist": SEED["app.home.checklist"]}


async def test_chat_html_is_validated(world, client, session_factory):
    await login(client)
    data = await form_of(client, "access")
    for bad in ("<script>alert(1)</script>", "<b>не закрыт", "Скобка {"):
        response = await save(client, "access", data, **{"body:access__active": bad})
        assert response.status_code == 422 and "field-error" in response.text
        assert "<script>alert" not in response.text
        answer = (await preview(client, "access", data | {"body:access.active": bad})).json()
        assert "access.active" in answer["errors"] and "access.active" not in answer["chat"]
    good = "<b>Открыто</b> до {ends_on} &lt;3"
    chat = (await preview(client, "access", data | {"body:access.active": good})).json()["chat"]
    assert chat["access.active"] == "<b>Открыто</b> до 4 января 2027 &lt;3"
    assert await bodies(session_factory, "access.active") == {"access.active": SEED["access.active"]}


async def test_conflict_writes_nothing_then_second_save_wins(world, client, session_factory):
    await login(client)
    data = await form_of(client, "home")
    async with session_factory.begin() as s:
        await s.execute(update(BotText).where(BotText.key == "app.home.checklist").values(body="Чужое"))
    mine = {"body:app__home__checklist": "Моё", "body:app__home__now": "вот-вот"}
    response = await save(client, "home", data, **mine)
    assert response.status_code == 409
    again = form_data(response.text)
    assert "Чужое" in response.text
    assert (again["body:app.home.checklist"], again["body:app.home.now"]) == ("Моё", "вот-вот")
    assert await bodies(session_factory, "app.home.checklist", "app.home.now") == {
        "app.home.checklist": "Чужое", "app.home.now": SEED["app.home.now"]}

    assert (await client.post(section_url("home"), data=again)).status_code == 303
    assert await bodies(session_factory, "app.home.checklist", "app.home.now") == {
        "app.home.checklist": "Моё", "app.home.now": "вот-вот"}


async def test_untouched_field_changed_elsewhere_is_not_a_conflict(world, client, session_factory):
    await login(client)
    data = await form_of(client, "home")
    async with session_factory.begin() as s:
        await s.execute(update(BotText).where(BotText.key == "app.home.checklist").values(body="Чужое"))
    assert (await save(client, "home", data, **{"body:app__home__now": "вот-вот"})).status_code == 303
    assert (await bodies(session_factory, "app.home.checklist"))["app.home.checklist"] == "Чужое"


async def test_roles_and_csrf(world, app, client, session_factory):
    assert (await client.get(URL)).status_code == 303
    assert (await client.post(section_url("home"), data={})).status_code == 401
    await login(client)
    data = await form_of(client, "home") | {"body:app.home.checklist": "Взлом"}
    for bad in ({"csrf_token": "x"}, {"csrf_token": ""}):
        assert (await client.post(section_url("home"), data=data | bad)).status_code == 403
        assert (await client.post(section_url("home", f"{URL}/preview"), data=data | bad)).status_code == 403

    # Отдельной роли «только чтение каталога» нет: либо весь раздел с правкой, либо ничего.
    support, _ = await sign_in(app, session_factory, "support")
    async with aclosing(support):
        token = CSRF_RE.search((await support.get("/users")).text).group(1)
        for url in (URL, f"{URL}/app.home.now"):
            assert (await support.get(url)).status_code == 403
        for url in (section_url("home"), section_url("home", f"{URL}/preview")):
            assert (await support.post(url, data=data | {"csrf_token": token})).status_code == 403
    editor, _ = await sign_in(app, session_factory, "catalog_editor")
    async with aclosing(editor):
        page = await editor.get(section_url("home"))
        assert page.status_code == 200 and "data-save-bar" in page.text
    assert await bodies(session_factory, "app.home.checklist") == {"app.home.checklist": SEED["app.home.checklist"]}


async def test_search_old_address_and_links(world, client, session_factory):
    await login(client)
    found = (await client.get(f"{URL}?q=Отметить в Telegram")).text
    assert 'href="/catalog/texts?section=home#t-app.home.mark_in_telegram"' in found
    assert "#t-checklist.none_open" in (await client.get(f"{URL}?q=checklist.none_open")).text
    assert "Ничего не нашлось" in (await client.get(f"{URL}?q=100%25_нет такого")).text

    moved = await client.get(f"{URL}/checklist.none_open")
    assert moved.headers["location"] == "/catalog/texts?section=checklist#t-checklist.none_open"
    assert (await client.get(f"{URL}/no.such")).status_code == 404
    assert (await client.get(section_url("nope"))).status_code == 404
    assert 'href="/surveys/questions"' in (await client.get(section_url("survey_chat"))).text

    assert "section=other" not in (await client.get(URL)).text
    async with session_factory.begin() as s:
        s.add(BotText(key="custom.note", description="Своя заметка", body="Привет"))
    assert "section=other" in (await client.get(URL)).text
    assert (await client.get(f"{URL}/custom.note")).headers["location"].endswith("section=other#t-custom.note")


async def test_preview_shows_draft_and_writes_nothing(world, client, session_factory):
    await login(client)

    async def database():
        async with session_factory() as s:
            return [
                [tuple(row) for row in await s.execute(
                    select(model.__table__).order_by(*model.__table__.primary_key.columns))]
                for model in (BotText, TelegramUser, SurveySettings, AdminAuditEvent)
            ]

    before = await database()
    data = await form_of(client, "home")
    answer = (await preview(client, "home", data | {
        "body:app.home.checklist": NASTY, "body:app.home.next_none": "Всё на сегодня",
        "body:app.home.week_hint": "Черновик недели {done} из {target}",
    })).json()
    assert answer["texts"]["app.home.checklist"] == NASTY  # клиентская подпись
    assert answer["screens"]["home"]["texts"]["app.home.checklist"] == NASTY
    assert "Черновик недели" in str(answer["screens"]["home"])  # серверная

    errors = (await preview(client, "errors", await form_of(client, "errors") | {
        "body:app.state.network_title": "Нет связи"})).json()
    assert errors["texts"]["app.state.network_title"] == "Нет связи" and errors["screens"] == {}

    survey = (await preview(client, "survey", await form_of(client, "survey") | {
        "body:app.survey.title": "Анкета {stage}"})).json()["screens"]
    assert "Анкета 1" in str(survey["survey"]) and "Анкета 1" in str(survey["survey_done"])

    broken = await preview(client, "home", data | {"body:app.home.week_stage": "{nope}"})
    assert broken.status_code == 422 and list(broken.json()["errors"]) == ["app.home.week_stage"]
    assert await database() == before


async def test_nasty_text_is_escaped_on_page(world, client, session_factory):
    await login(client)
    data = await form_of(client, "home")
    await save(client, "home", data, **{"body:app__home__checklist": NASTY})
    for url in (section_url("home"), f"{URL}?q=кавычки"):
        page = (await client.get(url)).text
        assert "<script>alert" not in page and "&lt;/script&gt;" in page
    assert (await form_of(client, "home"))["body:app.home.checklist"] == NASTY
