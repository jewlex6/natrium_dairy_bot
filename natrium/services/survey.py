"""Опрос по итогам этапа (этап 04): 4 вопроса с кнопками, ответы сохраняются по одному.

Определения вопросов — в коде (ключи и варианты), тексты — bot_texts `survey.*`. Сообщение редактируется в следующий
вопрос; после последнего опрос закрывается (`completed`), пишется событие `survey_completed`, показывается статус
доступа и контакт для продления (продление делает администратор). Сервис не вызывает Telegram и не коммитит.
Callback: `sv:<survey_id>:<вопрос>:<вариант>`.
"""

from dataclasses import dataclass
from datetime import datetime
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import Survey, SurveyAnswer, UserProfile
from natrium.services.access import format_access_end, get_access_status
from natrium.services.events import record_event
from natrium.services.texts import load_texts, render
from natrium.services.trainers import student_contact

CB_SURVEY = "sv:"

QUESTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("mood", ("great", "ok", "hard")),
    ("hardest", ("nutrition", "sleep", "activity", "time", "nothing")),
    ("coach", ("yes", "maybe", "no")),
    ("renew", ("yes", "think", "no")),
)
QUESTION_KEYS = tuple(k for k, _ in QUESTIONS)
OPTIONS = dict(QUESTIONS)


async def ensure_survey(session: AsyncSession, user_id: int, stage: int) -> int:
    """Опрос этапа (один на пользователя и этап); повтор возвращает существующий."""
    await session.execute(
        insert(Survey).values(user_id=user_id, stage=stage, status="open")
        .on_conflict_do_nothing(index_elements=[Survey.user_id, Survey.stage])
    )
    return int(await session.scalar(select(Survey.id).where(Survey.user_id == user_id, Survey.stage == stage)))


async def question_view(
    session: AsyncSession, survey_id: int, stage: int, question: str
) -> tuple[str, InlineKeyboardMarkup]:
    """Текст и кнопки вопроса `question`."""
    options = OPTIONS[question]
    keys = [f"survey.q.{question}", "survey.head"] + [f"survey.opt.{question}.{o}" for o in options]
    t = await load_texts(session, keys)
    number = QUESTION_KEYS.index(question) + 1
    body = render(t["survey.head"], stage=stage, n=number, total=len(QUESTIONS), raw={"question": t[f"survey.q.{question}"]})
    rows = [[InlineKeyboardButton(text=t[f"survey.opt.{question}.{o}"],
                                  callback_data=f"{CB_SURVEY}{survey_id}:{question}:{o}")] for o in options]
    return body, InlineKeyboardMarkup(inline_keyboard=rows)


async def first_question(session: AsyncSession, user_id: int, stage: int) -> tuple[int, str, InlineKeyboardMarkup]:
    survey_id = await ensure_survey(session, user_id, stage)
    body, markup = await question_view(session, survey_id, stage, QUESTION_KEYS[0])
    return survey_id, body, markup


@dataclass
class SurveyResult:
    status: str  # ok | already | denied
    text: str | None = None
    reply_markup: InlineKeyboardMarkup | None = None
    completed: bool = False


async def survey_answers(session: AsyncSession, survey_id: int) -> dict[str, str]:
    return {q: a for q, a in (await session.execute(
        select(SurveyAnswer.question_key, SurveyAnswer.answer).where(SurveyAnswer.survey_id == survey_id)
    )).all()}


async def answer_survey(
    session: AsyncSession, user_id: int, survey_id: int, question: str, option: str, now: datetime, settings: Settings
) -> SurveyResult:
    """Сохраняет ответ. Чужой, неизвестный или вышедший из порядка callback — denied (хендлер молчит)."""
    survey = await session.scalar(
        select(Survey).where(Survey.id == survey_id).with_for_update().execution_options(populate_existing=True)
    )
    if survey is None or survey.user_id != user_id or option not in OPTIONS.get(question, ()):
        return SurveyResult("denied")
    answers = await survey_answers(session, survey_id)
    index = QUESTION_KEYS.index(question)
    if question in answers:
        return SurveyResult("already")
    if survey.status != "open" or any(q not in answers for q in QUESTION_KEYS[:index]):
        return SurveyResult("denied")
    await session.execute(
        insert(SurveyAnswer).values(survey_id=survey_id, user_id=user_id, question_key=question, answer=option,
                                    answered_at=now)
        .on_conflict_do_nothing(index_elements=[SurveyAnswer.survey_id, SurveyAnswer.question_key])
    )
    answers[question] = option
    if index + 1 < len(QUESTION_KEYS):
        body, markup = await question_view(session, survey_id, survey.stage, QUESTION_KEYS[index + 1])
        return SurveyResult("ok", body, markup)
    survey.status, survey.completed_at = "completed", now
    await session.flush()
    await record_event(
        session, user_id=user_id, kind="survey_completed", event_key=f"survey_completed:{survey_id}", occurred_at=now,
        payload={"stage": survey.stage, "answers": answers},
    )
    return SurveyResult("ok", await done_text(session, user_id, answers, now, settings), None, completed=True)


async def done_text(
    session: AsyncSession, user_id: int, answers: dict[str, str], now: datetime, settings: Settings
) -> str:
    """Спасибо, статус доступа, как продлить; при coach=yes — строка про сопровождение с тренером."""
    t = await load_texts(session, [
        "survey.done", "survey.done.active", "survey.done.expired", "survey.done.none", "survey.done.contact",
        "survey.done.no_contact", "survey.done.coach", "trainer.survey_contact",
    ])
    status = await get_access_status(session, user_id, now=now)
    tz = (await session.scalar(select(UserProfile.timezone).where(UserProfile.user_id == user_id))) or settings.default_timezone
    ends_on = format_access_end(status.ends_at, tz) if status.ends_at else ""
    access = render(t[f"survey.done.{status.state}"], ends_on=ends_on)
    if ends_on and escape(ends_on) not in access:
        label = "Доступ открыт до" if status.is_active else "Доступ закончился"
        access += f"\n{label} {escape(ends_on)}."
    who, is_trainer = await student_contact(session, user_id, settings)
    contact = (
        render(t["trainer.survey_contact" if is_trainer else "survey.done.contact"], contact=who)
        if who else t["survey.done.no_contact"]
    )
    if not who:
        contact += "\nСвяжись с администратором через организатора, который пригласил тебя в бот."
    coach = t["survey.done.coach"] if answers.get("coach") == "yes" else ""
    parts = [t["survey.done"], access, contact] + ([coach] if coach else [])
    return "\n\n".join(p for p in parts if p)
