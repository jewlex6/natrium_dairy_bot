"""Опрос по итогам этапа: вопросы из базы, ответы сохраняются по одному, форма для конструктора админки.

Вопросы и варианты живые: ученик проходит активные по порядку `position`, текущий — первый без ответа.
Удаление — только `is_active=false`. Сообщение в чате редактируется в следующий вопрос; после последнего опрос
закрывается (`completed`), пишется событие `survey_completed`, показывается статус доступа и контакт для продления.
Сервис не вызывает Telegram и не коммитит. Callback: `sv:<survey_id>:<ключ вопроса>:<ключ варианта>`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from html import escape
from uuid import uuid4

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import BotOutbox, Survey, SurveyAnswer, SurveyOption, SurveyQuestion, SurveySettings, UserProfile
from natrium.services.access import format_access_end, get_access_status
from natrium.services.catalog_admin import EditConflict, ValidationFailed
from natrium.services.events import record_event
from natrium.services.habit_actions import Card, HabitContext, HabitError, STALE, SurveyView
from natrium.services.texts import load_texts, render
from natrium.services.trainers import student_contact

CB_SURVEY = "sv:"
MAX_QUESTIONS = 20
MIN_OPTIONS, MAX_OPTIONS = 2, 8
MAX_QUESTION_TEXT, MAX_LABEL = 300, 60


# --- прохождение ------------------------------------------------------------------------------------------------------

async def _settings(session: AsyncSession, *, lock: bool = False) -> SurveySettings:
    stmt = select(SurveySettings).where(SurveySettings.id == 1).execution_options(populate_existing=True)
    return (await session.scalars(stmt.with_for_update() if lock else stmt)).one()


async def _active_form(session: AsyncSession) -> list[tuple[SurveyQuestion, list[SurveyOption]]]:
    """Активные вопросы по порядку, каждый со своими активными вариантами (возможно, без них)."""
    questions = (await session.scalars(
        select(SurveyQuestion).where(SurveyQuestion.is_active)
        .order_by(SurveyQuestion.position, SurveyQuestion.id).execution_options(populate_existing=True)
    )).all()
    options: dict[int, list[SurveyOption]] = {}
    for option in (await session.scalars(
        select(SurveyOption).where(SurveyOption.is_active)
        .order_by(SurveyOption.position, SurveyOption.id).execution_options(populate_existing=True)
    )).all():
        options.setdefault(option.question_id, []).append(option)
    return [(q, options.get(q.id, [])) for q in questions]


@dataclass
class CurrentQuestion:
    question: SurveyQuestion
    options: list[SurveyOption]
    number: int
    total: int


async def _current(session: AsyncSession, answers: dict[str, str]) -> CurrentQuestion | None:
    # вопрос без вариантов ответить нечем: его как будто нет
    form = [(q, options) for q, options in await _active_form(session) if options]
    left = [(q, options) for q, options in form if q.key not in answers]
    if not left:
        return None
    return CurrentQuestion(*left[0], number=len(form) - len(left) + 1, total=len(form))


async def ensure_survey(session: AsyncSession, user_id: int, stage: int) -> int:
    """Опрос этапа (один на пользователя и этап); повтор возвращает существующий."""
    await session.execute(
        insert(Survey).values(user_id=user_id, stage=stage, status="open")
        .on_conflict_do_nothing(index_elements=[Survey.user_id, Survey.stage])
    )
    return int(await session.scalar(select(Survey.id).where(Survey.user_id == user_id, Survey.stage == stage)))


async def _question_message(
    session: AsyncSession, survey_id: int, stage: int, current: CurrentQuestion
) -> tuple[str, InlineKeyboardMarkup]:
    head = (await load_texts(session, ["survey.head"]))["survey.head"]
    body = render(head, stage=stage, n=current.number, total=current.total,
                  raw={"question": escape(current.question.text, quote=False)})
    rows = [[InlineKeyboardButton(text=o.label, callback_data=f"{CB_SURVEY}{survey_id}:{current.question.key}:{o.key}")]
            for o in current.options]
    return body, InlineKeyboardMarkup(inline_keyboard=rows)


async def first_question(
    session: AsyncSession, user_id: int, stage: int
) -> tuple[int, str, InlineKeyboardMarkup] | None:
    """Опрос этапа и сообщение с первым вопросом; None — опрос выключен или спрашивать нечего."""
    if not (await _settings(session)).enabled or await _current(session, {}) is None:
        return None
    survey_id = await ensure_survey(session, user_id, stage)
    current = await _current(session, await survey_answers(session, survey_id))
    if current is None:
        return None
    return survey_id, *await _question_message(session, survey_id, stage, current)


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


async def _state_message(
    session: AsyncSession, survey: Survey, now: datetime, settings: Settings
) -> tuple[str, InlineKeyboardMarkup | None] | None:
    """Каким должно быть сообщение опроса сейчас; None — опрос открыт, но спрашивать нечего."""
    answers = await survey_answers(session, survey.id)
    if survey.status == "completed":
        return await done_text(session, survey.user_id, answers, now, settings), None
    current = await _current(session, answers)
    return None if current is None else await _question_message(session, survey.id, survey.stage, current)


async def answer_survey(
    session: AsyncSession, user_id: int, survey_id: int, question: str, option: str, now: datetime, settings: Settings
) -> SurveyResult:
    """Сохраняет ответ. Чужой опрос и несуществующие ключи — denied (хендлер молчит).

    Убранный вопрос или вариант не записывается: возвращается текущий вопрос либо итог. Повтор — already,
    тоже с актуальным сообщением: ответ мог быть дан в Mini App раньше, чем сообщение ушло в чат.
    """
    survey = await session.scalar(
        select(Survey).where(Survey.id == survey_id).with_for_update().execution_options(populate_existing=True)
    )
    if survey is None or survey.user_id != user_id:
        return SurveyResult("denied")
    found = (await session.execute(
        select(SurveyQuestion, SurveyOption).join(SurveyOption, SurveyOption.question_id == SurveyQuestion.id)
        .where(SurveyQuestion.key == question, SurveyOption.key == option)
        .execution_options(populate_existing=True)
    )).first()
    if found is None:
        return SurveyResult("denied")
    question_row, option_row = found
    answers = await survey_answers(session, survey_id)
    if question in answers:
        message = await _state_message(session, survey, now, settings)
        return SurveyResult("already", *(message or (None, None)))
    if survey.status != "open":
        return SurveyResult("denied")
    if question_row.is_active and option_row.is_active:
        await session.execute(
            insert(SurveyAnswer).values(
                survey_id=survey_id, user_id=user_id, question_key=question, answer=option,
                question_text=question_row.text, answer_text=option_row.label, answered_at=now,
            ).on_conflict_do_nothing(index_elements=[SurveyAnswer.survey_id, SurveyAnswer.question_key])
        )
        answers[question] = option
    current = await _current(session, answers)
    if current is not None:
        return SurveyResult("ok", *await _question_message(session, survey_id, survey.stage, current))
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
    """Спасибо, статус доступа, как продлить; после варианта offers_trainer — строка про сопровождение с тренером."""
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
    offers = (await session.execute(
        select(SurveyQuestion.key, SurveyOption.key).join(SurveyOption, SurveyOption.question_id == SurveyQuestion.id)
        .where(SurveyOption.offers_trainer)
    )).all()
    coach = t["survey.done.coach"] if any(answers.get(q) == o for q, o in offers) else ""
    parts = [t["survey.done"], access, contact] + ([coach] if coach else [])
    return "\n\n".join(p for p in parts if p)


async def chat_update(
    session: AsyncSession, survey_id: int, now: datetime, settings: Settings
) -> tuple[int, int, str, InlineKeyboardMarkup | None] | None:
    """(chat_id, message_id, текст, кнопки) для уже отправленного сообщения опроса; None — менять нечего."""
    survey = await session.get(Survey, survey_id, populate_existing=True)
    if survey is None:
        return None
    sent = (await session.execute(
        select(BotOutbox.chat_id, BotOutbox.message_id)
        .where(BotOutbox.ref_key == f"survey:{survey.user_id}:{survey.stage}")
    )).first()
    if sent is None or sent.message_id is None:
        return None
    message = await _state_message(session, survey, now, settings)
    return None if message is None else (sent.chat_id, sent.message_id, *message)


# --- карточка Mini App ------------------------------------------------------------------------------------------------

async def _answer_in_app(
    ctx: HabitContext, survey_id: int, question: str, option: str, _value: str | None
) -> None:
    result = await answer_survey(ctx.session, ctx.user_id, survey_id, question, option, ctx.now, ctx.settings)
    if result.status != "ok":
        raise HabitError(STALE, 409)
    ctx.redraw_surveys.append(survey_id)
    if result.completed:
        ctx.survey_done = (survey_id, result.text)


async def home_card(ctx: HabitContext, plain: Callable[[str], str]) -> Card | None:
    """Первая карточка главной: вопрос открытого опроса последнего этапа или его итог сразу после ответа."""
    if ctx.survey_done is not None:
        survey_id, body = ctx.survey_done
        survey = await ctx.session.get(Survey, survey_id)
        title, text = ctx.t("app.survey.title", stage=survey.stage), plain(body)
        return Card(title=title, text=text, view=SurveyView(title=title, text=text, options=[]))
    settings = await _settings(ctx.session)
    if not (settings.enabled and settings.show_in_app):
        return None
    survey = await ctx.session.scalar(
        select(Survey).where(Survey.user_id == ctx.user_id).order_by(Survey.stage.desc()).limit(1)
        .execution_options(populate_existing=True)
    )
    if survey is None or survey.status != "open":
        return None
    current = await _current(ctx.session, await survey_answers(ctx.session, survey.id))
    if current is None:
        return None
    title = ctx.t("app.survey.title", stage=survey.stage)
    step = ctx.t("app.survey.step", n=current.number, total=current.total)
    options = [
        ctx.button(o.label, f"survey:{survey.id}:{current.question.key}:{o.key}",
                   partial(_answer_in_app, ctx, survey.id, current.question.key, o.key))
        for o in current.options
    ]
    return Card(
        title=title, text=f"{step}\n{current.question.text}", actions=options,
        view=SurveyView(title=title, step=step, text=current.question.text, options=options),
    )


# --- форма конструктора -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class OptionForm:
    id: int | None
    key: str | None
    label: str
    offers_trainer: bool


@dataclass(frozen=True)
class QuestionForm:
    id: int | None
    key: str | None
    text: str
    answered: int
    options: list[OptionForm]


@dataclass(frozen=True)
class SurveyForm:
    enabled: bool
    show_in_app: bool
    updated_at: datetime
    questions: list[QuestionForm]


@dataclass(frozen=True)
class SurveyDraft:
    enabled: bool
    show_in_app: bool
    questions: list[QuestionForm]  # key и answered в черновике пустые


@dataclass(frozen=True)
class SurveySaved:
    changed: bool
    open_surveys: int  # сколько учеников проходят опрос прямо сейчас


async def load_form(session: AsyncSession) -> SurveyForm:
    """Текущая форма опроса: только активные вопросы и варианты, по порядку; answered — ответов на вопрос."""
    settings = await _settings(session)
    answered = dict((await session.execute(
        select(SurveyAnswer.question_key, func.count()).group_by(SurveyAnswer.question_key)
    )).all())
    return SurveyForm(settings.enabled, settings.show_in_app, settings.updated_at, [
        QuestionForm(q.id, q.key, q.text, answered.get(q.key, 0),
                     [OptionForm(o.id, o.key, o.label, o.offers_trainer) for o in options])
        for q, options in await _active_form(session)
    ])


def validate_form(payload: dict) -> SurveyDraft:
    """Проверяет данные формы и возвращает черновик; ошибки — ValidationFailed с ключами `questions.0.options.1.label`."""
    errors: dict[str, str] = {}

    def line(value: object, key: str, limit: int, empty: str) -> str:
        value = value.strip() if isinstance(value, str) else ""
        if not value:
            errors[key] = empty
        elif "\n" in value or "\r" in value:
            errors[key] = "Текст должен быть в одну строку."
        elif len(value) > limit:
            errors[key] = f"Не длиннее {limit} символов."
        return value

    def item_id(value: object, key: str, seen: set[int]) -> int | None:
        if value is None:
            return None
        if type(value) is not int or value in seen:
            errors[key] = "Обнови страницу: форма устарела."
            return None
        seen.add(value)
        return value

    enabled, show_in_app = payload.get("enabled") is True, payload.get("show_in_app") is True
    raw = payload.get("questions")
    if not isinstance(raw, list):
        raw = []
    if len(raw) > MAX_QUESTIONS:
        raise ValidationFailed({"questions": f"Не больше {MAX_QUESTIONS} вопросов."})
    if not raw and enabled:
        errors["questions"] = "Добавь хотя бы один вопрос или выключи опрос."
    questions, question_ids, option_ids = [], set(), set()
    for i, item in enumerate(raw):
        item = item if isinstance(item, dict) else {}
        prefix = f"questions.{i}"
        body = line(item.get("text"), f"{prefix}.text", MAX_QUESTION_TEXT, "Напиши текст вопроса.")
        raw_options = item.get("options")
        if not isinstance(raw_options, list) or not MIN_OPTIONS <= len(raw_options) <= MAX_OPTIONS:
            errors[f"{prefix}.options"] = f"Нужно от {MIN_OPTIONS} до {MAX_OPTIONS} вариантов ответа."
            raw_options = []
        options, labels = [], set()
        for j, option in enumerate(raw_options):
            option = option if isinstance(option, dict) else {}
            key = f"{prefix}.options.{j}"
            label = line(option.get("label"), f"{key}.label", MAX_LABEL, "Напиши подпись варианта.")
            if label and label.casefold() in labels:
                errors[f"{key}.label"] = "Такой вариант уже есть."
            labels.add(label.casefold())
            options.append(OptionForm(item_id(option.get("id"), f"{key}.label", option_ids), None, label,
                                      option.get("offers_trainer") is True))
        questions.append(QuestionForm(item_id(item.get("id"), f"{prefix}.text", question_ids), None, body, 0, options))
    if errors:
        raise ValidationFailed(errors)
    return SurveyDraft(enabled, show_in_app, questions)


async def save_form(session: AsyncSession, draft: SurveyDraft, expected_updated_at: datetime) -> SurveySaved:
    """Сохраняет черновик: порядок — порядок в списке, пропавшее становится неактивным. Без commit.

    EditConflict — форму уже изменили; ValidationFailed — id не из активной формы.
    """
    settings = await _settings(session, lock=True)
    if settings.updated_at != expected_updated_at:
        raise EditConflict()
    current = {q.id: (q, {o.id: o for o in options}) for q, options in await _active_form(session)}

    errors = {}
    for i, item in enumerate(draft.questions):
        if item.id is not None and item.id not in current:
            errors[f"questions.{i}.text"] = "Этого вопроса уже нет. Обнови страницу."
        known = current.get(item.id, (None, {}))[1]
        for j, option in enumerate(item.options):
            if option.id is not None and option.id not in known:
                errors[f"questions.{i}.options.{j}.label"] = "Этого варианта уже нет. Обнови страницу."
    if errors:
        raise ValidationFailed(errors)

    changed = False

    def put(obj: object, **values: object) -> None:
        nonlocal changed
        for name, value in values.items():
            if getattr(obj, name) != value:
                setattr(obj, name, value)
                changed = True

    async def add(model: type, prefix: str, **values: object):
        nonlocal changed
        # ключ кнопки строится из id, поэтому сначала временный
        obj = model(key=uuid4().hex, **values)
        session.add(obj)
        await session.flush()
        obj.key = f"{prefix}{obj.id}"
        changed = True
        return obj

    put(settings, enabled=draft.enabled, show_in_app=draft.show_in_app)
    kept: set[int] = set()
    for position, item in enumerate(draft.questions, 1):
        if item.id is None:
            question = await add(SurveyQuestion, "q", text=item.text, position=position)
            options: dict[int, SurveyOption] = {}
        else:
            question, options = current[item.id]
            put(question, text=item.text, position=position)
        kept.add(question.id)
        kept_options: set[int] = set()
        for option_position, option in enumerate(item.options, 1):
            values = {"label": option.label, "position": option_position, "offers_trainer": option.offers_trainer}
            if option.id is None:
                await add(SurveyOption, "o", question_id=question.id, **values)
            else:
                kept_options.add(option.id)
                put(options[option.id], **values)
        for option_id, obj in options.items():
            if option_id not in kept_options:
                put(obj, is_active=False)
    for question_id, (obj, _) in current.items():
        if question_id not in kept:
            put(obj, is_active=False)
    if changed:
        settings.updated_at = func.clock_timestamp()
    await session.flush()
    if changed:
        await session.refresh(settings)
    open_surveys = await session.scalar(
        select(func.count(Survey.user_id.distinct())).where(Survey.status == "open")
    )
    return SurveySaved(changed, int(open_surveys or 0))
