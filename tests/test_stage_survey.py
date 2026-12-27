"""Итог этапа (этап 04, фаза A): картинка (sendPhoto) и опрос после 4-й недели.

Сквозные сценарии: недели играются планировщиком, нажатия `sv:` идут через Dispatcher; «перезапуск» — новые
dispatcher и планировщик на той же базе. Картинка проверяется как настоящий PNG 1080×1080.
"""

import io
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto
from PIL import Image
from sqlalchemy import update
from natrium.bot.app import build_dispatcher
from natrium.models import Survey, SurveyAnswer, SurveySettings
from natrium.services.progression_outbox import enqueue_message
from natrium.services.rewards_rules import EFFECT_PARTY
from natrium.services.stage_image import render_stage_image
from tests.factories import db_all, events_of, msk, outbox_of
from tests.telegram import net_error
from tests.test_onboarding import buttons
from tests.test_progression import play, setup

VEG = {"nutrition.vegetables": {}}
PNG = b"\x89PNG\r\n\x1a\n"
PAYLOAD = {
    "title": "Этап 1 · Фундамент", "subtitle": "Недели 1–4", "days_done": 24, "days_total": 28,
    "days_label": "Дней заполнено: 24 из 28",
    "directions": [{"title": "Питание", "value": "выполнено 18 раз", "level": "уровень 2"},
                   {"title": "Сон", "value": "выполнено 20 раз", "level": ""},
                   {"title": "Активность", "value": "выполнено 15 раз", "level": "уровень 1"}],
    "checkpoints_head": "Чек-поинты этапа", "checkpoints": ["Овощи в 2 приёма пищи"],
    "stats": [{"label": "Очки", "value": "1240"}, {"label": "Статус", "value": "В ритме"},
              {"label": "Лучшая серия", "value": "12 дней"}, {"label": "Заморозки", "value": "2"}],
    "brand": "Натриум",
}


async def play_stage(world, uid) -> None:
    for week in (1, 2, 3, 4):
        await play(world, uid, week, {"nutrition": 6})
    await world.tick(msk(2026, 12, 29, 8, 0))  # утро после дедлайна дня 28: сообщения очереди уходят


def call_index(world, predicate) -> int:
    return next(i for i, c in enumerate(world.rec.calls) if predicate(c))


def survey_message(world):
    """Свежее видимое сообщение с кнопками опроса → (сообщение, {ответ: callback})."""
    for msg in reversed(world.rec.screen()):
        found = buttons(msg)
        if any(d.startswith("sv:") for d in found.values()):
            return msg, found
    raise KeyError("sv:")


def edits(world, message_id: int) -> list[EditMessageText]:
    return [c for c in world.rec.sent(EditMessageText) if c.message_id == message_id]


def toasts(world):
    return [c.text for c in world.rec.sent(AnswerCallbackQuery)]


async def answer_current(world, label: str):
    msg, found = survey_message(world)
    await world.press(found[label], message_id=msg.id)
    return msg


# --- картинка и порядок сообщений ---------------------------------------------------------------------------------

async def test_week_four_sends_summary_then_valid_png_then_survey(world):
    uid = await setup(world, VEG)
    await play_stage(world, uid)
    summary = call_index(world, lambda c: isinstance(c, SendMessage) and "Итоги недели 4" in c.text)
    photo = call_index(world, lambda c: isinstance(c, SendPhoto))
    first_q = call_index(world, lambda c: isinstance(c, SendMessage) and "Опрос по итогам этапа 1" in c.text)
    assert summary < photo < first_q
    (call,) = world.rec.sent(SendPhoto)
    assert call.message_effect_id == EFFECT_PARTY and "Итоги этапа 1: Фундамент" in call.caption
    assert "Дней заполнено: 24 из 28" in call.caption
    (png,) = world.rec.photos
    assert png.startswith(PNG)
    img = Image.open(io.BytesIO(png))
    img.load()
    assert img.size == (1080, 1080) and img.format == "PNG"
    assert [m.kind for m in await outbox_of(world) if m.kind in ("stage_image", "survey")] == ["stage_image", "survey"]
    row = next(m for m in await outbox_of(world, "stage_image"))
    assert row.media == "photo" and row.payload["title"] == "Этап 1 · Фундамент"
    assert row.payload["days_done"] == 24 and row.payload["stats"][0]["label"] == "Очки"
    assert int(row.payload["stats"][0]["value"]) > 0  # очки на момент закрытия этапа
    assert row.payload["stats"][3] == {"label": "Заморозки", "value": "0"}  # в каждой неделе по пустому дню: стартовая заморозка потрачена, идеальных недель нет


async def test_repeated_ticks_and_week_close_do_not_duplicate_image_or_survey(world):
    uid = await setup(world, VEG)
    await play_stage(world, uid)
    for hours in (1, 2):
        await world.tick(msk(2026, 12, 29, 8 + hours, 0))
        await world.new_scheduler().tick()
    assert len(world.rec.sent(SendPhoto)) == 1
    assert len([c for c in world.sends() if "Опрос по итогам этапа 1" in c.text]) == 1
    assert len(await db_all(world, Survey)) == 1 and uid


def test_render_stage_image_handles_long_texts_and_returns_png():
    long = {**PAYLOAD, "title": "Этап 4 · " + "Очень длинное название этапа " * 3,
            "directions": [{"title": "Активность " * 8, "value": "выполнено 1234567 раз " * 3, "level": "уровень 8"}] * 3,
            "checkpoints": ["Подъём в окне 1 час и ещё много слов в названии уровня " * 3] * 5}
    for payload in (PAYLOAD, long):
        data = render_stage_image(payload)
        assert data.startswith(PNG) and Image.open(io.BytesIO(data)).size == (1080, 1080)


# --- опрос ---------------------------------------------------------------------------------------------------------

async def test_four_answers_saved_repeat_does_not_duplicate_and_renewal_message_at_the_end(world):
    uid = await setup(world, VEG)
    await play_stage(world, uid)
    first, found = survey_message(world)
    assert set(found) == {"Отлично", "Нормально", "Было тяжело"}
    (survey,) = await db_all(world, Survey)
    old_cb = found["Отлично"]
    assert old_cb == f"sv:{survey.id}:mood:great"
    await world.press(old_cb, message_id=first.id)
    assert "вопрос 2 из 4" in edits(world, first.id)[-1].text
    await world.press(old_cb, message_id=first.id)  # повтор: уже отвечено, ответ не дублируется
    assert toasts(world)[-1] == "Уже отвечено." and "вопрос 2 из 4" in edits(world, first.id)[-1].text
    assert len(await db_all(world, SurveyAnswer)) == 1
    await answer_current(world, "🥦 Питание")
    assert "вопрос 3 из 4" in edits(world, first.id)[-1].text
    await answer_current(world, "Да, нужна")
    assert "вопрос 4 из 4" in edits(world, first.id)[-1].text
    await answer_current(world, "Пока думаю")
    final = edits(world, first.id)[-1]
    assert final.reply_markup is None and "Спасибо за ответы" in final.text
    assert "Доступ открыт до" in final.text and "По вопросам о доступе напиши @natrium_test" in final.text
    assert "UTC" not in final.text
    assert "Поддержка тренера" in final.text  # coach = yes
    answers = {a.question_key: a.answer for a in await db_all(world, SurveyAnswer)}
    assert answers == {"mood": "great", "hardest": "nutrition", "coach": "yes", "renew": "think"}
    (survey,) = await db_all(world, Survey)
    assert survey.status == "completed" and survey.completed_at is not None
    assert len(await events_of(world, "survey_completed")) == 1
    await world.press(old_cb, message_id=first.id)
    await world.press(f"sv:{survey.id}:renew:yes", message_id=first.id)
    assert toasts(world)[-1] == "Уже отвечено."
    assert len(await db_all(world, SurveyAnswer)) == 4 and len(await events_of(world, "survey_completed")) == 1
    assert uid


async def test_coach_not_needed_has_no_coach_line(world):
    uid = await setup(world, VEG)
    await play_stage(world, uid)
    for label in ("Нормально", "Ничего, всё шло легко", "Нет", "Да, продолжаю"):
        msg = await answer_current(world, label)
    assert "Поддержка тренера" not in edits(world, msg.id)[-1].text and uid


async def test_answers_survive_restart(world):
    uid = await setup(world, VEG)
    await play_stage(world, uid)
    msg = await answer_current(world, "Отлично")
    await answer_current(world, "⏱ Не хватало времени")
    world.dp = build_dispatcher(world.session_factory, world.clock, world.settings)  # перезапуск бота
    world.scheduler = world.new_scheduler()
    await world.tick(msk(2026, 12, 29, 12, 0))
    assert len(world.rec.sent(SendPhoto)) == 1  # после перезапуска ничего не отправлено повторно
    assert "вопрос 3 из 4" in edits(world, msg.id)[-1].text
    await answer_current(world, "Возможно")
    await answer_current(world, "Да, продолжаю")
    answers = {a.question_key: a.answer for a in await db_all(world, SurveyAnswer)}
    assert answers == {"mood": "great", "hardest": "time", "coach": "maybe", "renew": "yes"}
    assert "Спасибо за ответы" in edits(world, msg.id)[-1].text and uid


async def test_foreign_and_unknown_callbacks_are_silent(world):
    uid = await setup(world, VEG)
    await play_stage(world, uid)
    msg, found = survey_message(world)
    (survey,) = await db_all(world, Survey)
    before_edits = len(world.rec.sent(EditMessageText))
    await world.press(found["Отлично"], telegram_id=888, message_id=msg.id)  # чужой
    await world.press(f"sv:{survey.id}:coach:bogus", message_id=msg.id)
    await world.press(f"sv:{survey.id}:mood:bogus", message_id=msg.id)  # неизвестный вариант
    await world.press("sv:9999:mood:great", message_id=msg.id)  # чужой/устаревший опрос
    assert len(world.rec.sent(EditMessageText)) == before_edits and await db_all(world, SurveyAnswer) == []
    assert toasts(world)[-4:] == [None] * 4 and uid


async def test_disabled_survey_leaves_the_rest_of_stage_outcome(world):
    uid = await setup(world, VEG)
    async with world.session_factory() as s:
        await s.execute(update(SurveySettings).values(enabled=False))
        await s.commit()
    await play_stage(world, uid)
    assert len(world.rec.sent(SendPhoto)) == 1
    assert any("Итоги недели 4" in m.text for m in world.sends())
    assert await outbox_of(world, "survey") == [] and await db_all(world, Survey) == []


async def test_survey_and_image_arrive_after_access_has_expired(world):
    uid = await setup(world, VEG, access_days=28)
    await play_stage(world, uid)
    assert world.rec.sent(SendPhoto) and any("Опрос по итогам" in t.text for t in world.sends())
    for label in ("Отлично", "Ничего, всё шло легко", "Нет", "Да, продолжаю"):
        msg = await answer_current(world, label)
    assert "Доступ на паузе" in edits(world, msg.id)[-1].text and uid


# --- отправка: эффекты и ошибки -------------------------------------------------------------------------------------

async def enqueue_photo(world, uid, key="t:photo", **kw):
    async with world.session_factory() as s:
        await enqueue_message(s, user_id=uid, kind="stage_image", ref_key=key, body=f"подпись {key}",
                              not_before=world.clock.now(), media="photo", payload=PAYLOAD, **kw)
        await s.commit()


def bad_request() -> TelegramBadRequest:
    return TelegramBadRequest(method=SendPhoto(chat_id=1, photo="x"), message="Bad Request: effect not allowed")


async def test_photo_effect_rejected_is_resent_without_effect(world):
    uid = await setup(world, VEG)
    await enqueue_photo(world, uid, effect_id=EFFECT_PARTY)
    world.rec.fail_next(SendPhoto, bad_request())
    await world.scheduler._outbox()
    assert [c.message_effect_id for c in world.rec.sent(SendPhoto)] == [EFFECT_PARTY, None]
    assert (await outbox_of(world))[0].state == "sent"


async def test_photo_failure_falls_back_to_caption_text_and_uncertain_is_retried_later(world):
    uid = await setup(world, VEG)
    await enqueue_photo(world, uid, key="t:failed")
    await enqueue_photo(world, uid, key="t:net")
    world.rec.fail_next(SendPhoto, bad_request())
    world.rec.fail_next(SendPhoto, net_error())
    await world.scheduler._outbox()
    await world.scheduler._outbox()
    assert len(world.rec.sent(SendPhoto)) == 2
    assert [t.text for t in world.sends() if t.text.startswith("подпись")] == ["подпись t:failed"]
    states = {m.ref_key: m.state for m in await outbox_of(world)}
    assert states == {"t:failed": "sent", "t:net": "pending"}  # итог этапа повторяется после паузы
    world.clock.advance(minutes=1)
    await world.scheduler._outbox()
    assert len(world.rec.sent(SendPhoto)) == 3
    assert {m.state for m in await outbox_of(world)} == {"sent"}
