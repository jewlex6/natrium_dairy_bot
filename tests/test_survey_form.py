"""Опрос из базы: миграция 0031, живой набор вопросов, функции конструктора, карточка Mini App, чат."""

import asyncio
import html
from contextlib import asynccontextmanager

import pytest
from aiogram.methods import EditMessageText
from alembic import command
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.cli import alembic_config
from natrium.models import (
    AccessPeriod, BotText, Survey, SurveyAnswer, SurveyOption, SurveyQuestion, SurveySettings,
)
from natrium.services.admin_queries import survey_overview
from natrium.services.catalog_admin import EditConflict, ValidationFailed
from natrium.services.catalog import seed_catalog
from natrium.services.survey import (
    ensure_survey, first_question, load_form, save_form, validate_form,
)
from tests.factories import create_user, db_all, events_of
from tests.test_habit_api import PATH, authorization, habit_client, screen_get  # noqa: F401


def payload(form, **changes) -> dict:
    data = {
        "enabled": form.enabled, "show_in_app": form.show_in_app,
        "questions": [
            {"id": q.id, "text": q.text,
             "options": [{"id": o.id, "label": o.label, "offers_trainer": o.offers_trainer} for o in q.options]}
            for q in form.questions
        ],
    }
    return data | changes


async def edit(world, change) -> None:
    async with world.session_factory() as s:
        form = await load_form(s)
        data = payload(form)
        change(data)
        await save_form(s, validate_form(data), form.updated_at)
        await s.commit()


async def open_survey(world, uid: int, stage: int = 1) -> int:
    async with world.session_factory() as s:
        survey_id = await ensure_survey(s, uid, stage)
        await s.commit()
    return survey_id


async def answers_of(world) -> dict[str, str]:
    return {a.question_key: a.answer for a in await db_all(world, SurveyAnswer)}


def last_edit(world) -> EditMessageText:
    return world.rec.sent(EditMessageText)[-1]


async def test_0031_moves_edited_labels_and_old_answers(database_url, engine, session_factory):
    cfg = alembic_config(database_url)
    await asyncio.to_thread(command.downgrade, cfg, "0030")
    try:
        async with session_factory.begin() as s:
            uid = await s.scalar(text("INSERT INTO telegram_users (telegram_id) VALUES (31001) RETURNING id"))
            survey_id = await s.scalar(text(
                "INSERT INTO surveys (user_id, stage) VALUES (:u, 1) RETURNING id"), {"u": uid})
            await s.execute(text(
                "INSERT INTO survey_answers (survey_id, user_id, question_key, answer, answered_at) "
                "VALUES (:s, :u, 'mood', 'great', now()), (:s, :u, 'hardest', 'sleep', now())"),
                {"s": survey_id, "u": uid})
            for key, body in (("survey.q.mood", "Как тебе &lt;этап&gt;?"), ("survey.opt.mood.great", "Супер &amp; ок")):
                await s.execute(text("INSERT INTO bot_texts (key, body, description) VALUES (:k, :b, 'x')"),
                                {"k": key, "b": body})
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "0031")
        await asyncio.to_thread(command.upgrade, cfg, "head")
    async with session_factory() as s:
        form = await load_form(s)
        assert [q.key for q in form.questions] == ["mood", "hardest", "coach", "renew"]
        assert form.enabled and not form.show_in_app
        assert form.questions[0].text == "Как тебе <этап>?" and form.questions[0].options[0].label == "Супер & ок"
        assert form.questions[1].text == "Что было труднее всего?"
        assert [o.key for o in form.questions[2].options if o.offers_trainer] == ["yes"]
        rows = (await s.scalars(select(SurveyAnswer).order_by(SurveyAnswer.id))).all()
        assert [(a.question_text, a.answer_text) for a in rows] == [
            ("Как тебе <этап>?", "Супер & ок"), ("Что было труднее всего?", "😴 Сон")]
        assert (await s.scalars(select(BotText.key).where(BotText.key.like("survey.q.%")))).all() == []


async def test_seed_does_not_restore_removed_question(world):
    await edit(world, lambda d: d["questions"].pop())
    async with world.session_factory() as s:
        await seed_catalog(s)
        await s.commit()
        assert [q.key for q in (await load_form(s)).questions] == ["mood", "hardest", "coach"]
        assert (await s.scalars(select(BotText.key).where(BotText.key.like("survey.opt.%")))).all() == []


async def test_old_button_reorder_add_and_remove_in_the_middle(world):
    uid = await create_user(world)
    sid = await open_survey(world, uid)
    await world.press(f"sv:{sid}:mood:ok")  # кнопка прежнего вида
    assert "вопрос 2 из 4" in last_edit(world).text

    def change(d):
        mood, hardest, coach, renew = d["questions"]
        new = {"id": None, "text": "Новый <вопрос>?", "options": [
            {"id": None, "label": "Раз"}, {"id": None, "label": "Два", "offers_trainer": True}]}
        d["questions"] = [new, renew, mood, coach]  # hardest убран

    await edit(world, change)
    await world.press(f"sv:{sid}:hardest:sleep")  # убранный вопрос: не пишется, показан текущий
    assert await answers_of(world) == {"mood": "ok"}
    current = last_edit(world)
    assert "вопрос 2 из 4" in current.text and "Новый &lt;вопрос&gt;?" in current.text
    new_buttons = [b.callback_data for row in current.reply_markup.inline_keyboard for b in row]
    await world.press(f"sv:{sid}:coach:no")  # активный вопрос принимается вне порядка
    assert await answers_of(world) == {"mood": "ok", "coach": "no"}
    assert all(len(data.encode()) <= 64 for data in new_buttons)
    await world.press(new_buttons[1])
    await world.press(f"sv:{sid}:renew:yes")
    (survey,) = await db_all(world, Survey)
    assert survey.status == "completed" and "Поддержка тренера" in last_edit(world).text
    (event,) = await events_of(world, "survey_completed")
    assert event.payload["answers"] == await answers_of(world)


async def test_removed_option_is_not_saved_and_removed_tail_completes(world):
    uid = await create_user(world)
    sid = await open_survey(world, uid)
    await world.press(f"sv:{sid}:mood:ok")

    def change(d):
        d["questions"] = d["questions"][:2]
        d["questions"][1]["options"] = d["questions"][1]["options"][1:]

    await edit(world, change)
    await world.press(f"sv:{sid}:hardest:nutrition")
    assert await answers_of(world) == {"mood": "ok"} and "вопрос 2 из 2" in last_edit(world).text
    await edit(world, lambda d: d["questions"].pop())
    await world.press(f"sv:{sid}:hardest:sleep")
    (survey,) = await db_all(world, Survey)
    assert survey.status == "completed" and await answers_of(world) == {"mood": "ok"}
    assert "Спасибо за ответы" in last_edit(world).text


async def test_history_keeps_texts_and_trainer_flag_follows_option(world):
    uid = await create_user(world)
    sid = await open_survey(world, uid)
    await world.press(f"sv:{sid}:mood:ok")

    def change(d):
        d["questions"][0]["text"] = "Другой вопрос"
        d["questions"][0]["options"][1]["label"] = "Другой ответ"
        d["questions"][2]["options"][0]["offers_trainer"] = False

    await edit(world, change)
    for press in ("hardest:sleep", "coach:yes", "renew:no"):
        await world.press(f"sv:{sid}:{press}")
    assert "Поддержка тренера" not in last_edit(world).text
    async with world.session_factory() as s:
        (row,) = await survey_overview(s)
    assert row.items[0] == ("Как прошёл этап?", "Нормально") and (row.answered, row.total) == (4, 4)


async def test_disabled_or_empty_survey_is_not_created(world):
    uid = await create_user(world)
    async with world.session_factory() as s:
        await s.execute(update(SurveySettings).values(enabled=False))
        assert await first_question(s, uid, 1) is None
        await s.execute(update(SurveySettings).values(enabled=True))
        await s.execute(update(SurveyOption).values(is_active=False))
        assert await first_question(s, uid, 1) is None
        await s.commit()
    assert await db_all(world, Survey) == []


async def test_question_without_options_is_skipped(world):
    uid = await create_user(world)
    async with world.session_factory() as s:
        mood = await s.scalar(select(SurveyQuestion.id).where(SurveyQuestion.key == "mood"))
        await s.execute(update(SurveyOption).where(SurveyOption.question_id == mood).values(is_active=False))
        _, body, _ = await first_question(s, uid, 1)
    assert "вопрос 1 из 3" in body and "труднее всего" in body


async def test_form_validation():
    async def errors(data) -> set[str]:
        with pytest.raises(ValidationFailed) as error:
            validate_form(data)
        return set(error.value.errors)

    assert await errors({"enabled": True, "questions": []}) == {"questions"}
    assert validate_form({"enabled": False, "questions": []}).questions == []
    assert await errors({"questions": [{"id": None, "text": "а" * 301, "options": [{"label": "x"}]}]}) == {
        "questions.0.text", "questions.0.options"}
    assert await errors({"questions": [{"id": None, "text": "две\nстроки", "options": [
        {"label": "Да"}, {"label": "да "}, {"label": ""}, {"label": "б" * 61}]}]}) == {
        "questions.0.text", "questions.0.options.1.label", "questions.0.options.2.label",
        "questions.0.options.3.label"}
    assert await errors({"questions": [{}] * 21}) == {"questions"}


async def test_save_form_version_and_unknown_ids(world):
    uid = await create_user(world)
    await open_survey(world, uid)
    async with world.session_factory() as s:
        form = await load_form(s)
        saved = await save_form(s, validate_form(payload(form)), form.updated_at)
        assert (saved.changed, saved.open_surveys) == (False, 1)
        assert (await load_form(s)).updated_at == form.updated_at
        await s.commit()
    await edit(world, lambda d: d.update(show_in_app=True))
    async with world.session_factory() as s:
        with pytest.raises(EditConflict):
            await save_form(s, validate_form(payload(form)), form.updated_at)
    async with world.session_factory() as s:
        fresh = await load_form(s)
        assert fresh.show_in_app and fresh.updated_at > form.updated_at
        data = payload(fresh)
        data["questions"][0]["options"][0]["id"] = fresh.questions[1].options[0].id + 1000
        with pytest.raises(ValidationFailed) as error:
            await save_form(s, validate_form(data), fresh.updated_at)
        assert set(error.value.errors) == {"questions.0.options.0.label"}


# --- Mini App --------------------------------------------------------------------------------------------------------

class FakeBot:
    def __init__(self, bot):
        self.bot = bot

    @asynccontextmanager
    async def context(self):
        yield self.bot

async def app_on(world) -> None:
    await edit(world, lambda d: d.update(show_in_app=True))


def survey_card(screen) -> dict | None:
    found = [c for c in screen["cards"] if c.get("view", {}).get("type") == "survey"]
    assert not found or screen["cards"][0] == found[0]
    return found[0] if found else None


async def sent_survey(world, uid: int) -> int:
    """Опрос с уже отправленным в чат сообщением."""
    async with world.session_factory() as s:
        sid, body, _ = await first_question(s, uid, 1)
        await s.execute(text(
            "INSERT INTO bot_outbox (user_id, chat_id, kind, ref_key, body, not_before, state, message_id) "
            "VALUES (:u, 777, 'survey', :ref, :body, now(), 'sent', 4242)"),
            {"u": uid, "ref": f"survey:{uid}:1", "body": body})
        await s.commit()
    return sid


async def test_app_card_answers_result_and_chat_message(world, habit_client, clock, monkeypatch):  # noqa: F811
    uid = await create_user(world)
    monkeypatch.setattr("natrium.diary_api.make_bot", lambda settings, **kw: FakeBot(world.bot))
    auth = authorization(777, clock.now())
    sid = await sent_survey(world, uid)
    assert survey_card(await screen_get(habit_client, auth)) is None  # показ выключен
    await app_on(world)
    screen = await screen_get(habit_client, auth)
    for number, label in enumerate(("Отлично", "😴 Сон", "Да, нужна", "Нет"), 1):
        view = survey_card(screen)["view"]
        assert (view["title"], view["step"]) == ("Опрос · этап 1", f"Вопрос {number} из 4")
        action = next(o["action"] for o in view["options"] if o["label"] == label)
        response = await habit_client.post(PATH, headers=auth, json={"action": action})
        assert response.status_code == 200, response.text
        screen = response.json()
        edited = last_edit(world)
        assert (edited.chat_id, edited.message_id) == (777, 4242)
        assert f"вопрос {number + 1} из 4" in edited.text if number < 4 else "Спасибо за ответы" in edited.text
    done = survey_card(screen)["view"]
    assert done["options"] == [] and "step" not in done
    assert "Спасибо за ответы" in done["text"] and "Поддержка тренера" in done["text"] and "<" not in done["text"]
    assert html.unescape(done["text"]) == done["text"]
    assert survey_card(await screen_get(habit_client, auth)) is None
    assert await answers_of(world) == {"mood": "great", "hardest": "sleep", "coach": "yes", "renew": "no"}
    assert (await habit_client.post(PATH, headers=auth, json={"action": action})).status_code == 409
    await world.press(f"sv:{sid}:mood:ok")
    assert len(await db_all(world, SurveyAnswer)) == 4


async def test_app_card_follows_chat_and_requires_access(world, habit_client, clock):  # noqa: F811
    uid = await create_user(world)
    auth = authorization(777, clock.now())
    await app_on(world)
    sid = await open_survey(world, uid)
    await world.press(f"sv:{sid}:mood:ok")
    assert survey_card(await screen_get(habit_client, auth))["view"]["step"] == "Вопрос 2 из 4"
    async with world.session_factory() as s:
        await s.execute(update(AccessPeriod).values(starts_at=clock.now().replace(year=2020),
                                                    ends_at=clock.now().replace(year=2021)))
        await s.commit()
    assert (await habit_client.get(PATH, headers=auth)).status_code == 403
