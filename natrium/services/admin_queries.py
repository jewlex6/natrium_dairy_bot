"""Источники данных для админки (этап 05): профиль ученика и обзор опросов. Только чтение, без aiogram.

Все данные берутся из PostgreSQL и переживают перезапуск. Проценты — те же `UserStats`, что показывает бот
(`services/stats.py`), поэтому расхождений между ботом и админкой нет.
"""

from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import (
    AccessPeriod,
    AdminUser,
    Assignment,
    Checklist,
    ChecklistLine,
    ContentDelivery,
    DirectionWeek,
    PointsLedger,
    ProgramWeek,
    Survey,
    SurveyAnswer,
    SurveyOption,
    SurveyQuestion,
    TelegramUser,
    UserAchievement,
    UserProfile,
)
from natrium.services.access import AccessStatus, access_history, get_access_status
from natrium.services.admin_students import DirectionInfo, WeekResult, weekly_results
from natrium.services.path import TRANSITION_EXPLANATION, DirectionPath, current_week_progress
from natrium.services.progression_rules import stage_of, stage_title
from natrium.services.schedule import local_today
from natrium.services.stats import WINDOW_EXPLANATION, UserStats, display_week, user_stats, week_strip
from natrium.services.workouts import WORKOUT_LABELS

DEFAULT_WEEKS = 8
DEFAULT_CHECKLISTS = 14  # размер страницы истории чек-листов
MAX_WEEKS = 52
POINT_DAYS = 14  # лента очков: столько последних дней с начислениями, каждый день целиком


@dataclass
class ChecklistWithLines:
    checklist: Checklist
    lines: list[ChecklistLine]


@dataclass
class SurveyWithAnswers:
    survey: Survey
    answers: dict[str, str]  # question_key → answer
    # (вопрос, ответ) для показа: что ученик видел; у незавершённого опроса следом вопросы без ответа (None)
    items: list[tuple[str, str | None]]
    answered: int  # отвечено из активных вопросов
    total: int  # активных вопросов


@dataclass(frozen=True)
class DirectionCard:
    """Карточка направления в профиле: уровень, на котором человек сейчас, и неделя, как в Mini App."""

    code: str
    emoji: str
    title: str
    state: str  # active | setup | scheduled | deferred | maintenance | not_onboarded | none
    number: int  # «Уровень N из M»
    total: int
    steps: list[str]  # по отрезку на уровень: done | current | future
    task_title: str | None = None
    difficulty: int = 1
    done: int | None = None  # «На этой неделе done из per_week»
    per_week: int | None = None
    plan_b: bool = False
    accelerated: bool = False
    personal: bool = False  # своя частота
    next_setup: bool = False  # следующий уровень ждёт настройки, пока идёт прежний
    starts_week: int | None = None  # неделя запланированного уровня


def direction_cards(
    paths: list[DirectionPath], assignments: list[Assignment], progress: list, *, onboarded: bool,
) -> list[DirectionCard]:
    """Порядок направлений — как в `direction_paths` (из базы). `progress` — `current_week_progress`."""
    cards = []
    live = {row.assignment.id: row for row in progress}
    for path in paths:
        mine = [a for a in assignments if a.direction_code == path.code]
        active = next((a for a in mine if a.id == path.current_assignment_id), None)
        row = next((r for r in progress if r.assignment.direction_code == path.code), None)
        if active is not None and active.id in live:
            row = live[active.id]
        scheduled = next((a for a in mine if a.status == "scheduled"), None)
        setup = next((a for a in mine if a.status == "setup"), None)
        deferred = next((a for a in mine if a.status == "deferred"), None)
        if path.maintenance:
            state = "maintenance"
        elif row is not None:
            state = "active"
        elif setup is not None:
            state = "setup" if onboarded else "not_onboarded"
        elif scheduled is not None:
            state = "scheduled"
        elif deferred is not None:
            state = "deferred"
        else:
            state = "none" if onboarded else "not_onboarded"
        shown = row.assignment if row is not None else scheduled or setup or deferred
        index = None
        if state == "active":
            index = next((i for i, level in enumerate(path.levels)
                          if level.title == row.basis.title and level.state in ("current", "done")), None)
        if index is None:
            index = max(path.current_index - 1, 0)
        level = path.levels[index] if index < len(path.levels) else None
        steps = [
            "done" if path.maintenance or lv.state == "done" else ("current" if i == index else "future")
            for i, lv in enumerate(path.levels)
        ]
        if not path.maintenance and state == "active" and index < len(steps):
            steps[index] = "current"
        if state in ("not_onboarded", "none"):
            steps = ["future"] * len(steps)
        title = row.basis.title if row is not None else (level.title if level and state != "none" else None)
        cards.append(DirectionCard(
            path.code, path.emoji, path.title, state,
            path.total if path.maintenance else min(index + 1, path.total), path.total, steps,
            task_title=title, difficulty=level.difficulty if level else 1,
            done=row.credited if row is not None else None,
            per_week=row.basis.per_week if row is not None else None,
            plan_b=row.basis.plan_b if row is not None else bool(shown and shown.plan_b),
            accelerated=row.basis.accelerated if row is not None else bool(shown and shown.accelerated),
            personal=bool(shown and shown.personal_per_week and shown.personal_per_week != (
                shown.target_per_week or shown.level_snapshot.get("target_per_week"))),
            next_setup=state == "active" and setup is not None,
            starts_week=scheduled.starts_program_week if scheduled else None,
        ))
    return cards


@dataclass(frozen=True)
class AccessRecord:
    period: AccessPeriod
    granted_by: str | None  # None — система / CLI
    removed_by: str | None


async def access_records(session: AsyncSession, user_id: int) -> list[AccessRecord]:
    """История доступа с именами администраторов, новые сверху."""
    periods = await access_history(session, user_id)
    ids = {i for p in periods for i in (p.granted_by_admin_id, p.removed_by_admin_id) if i is not None}
    names = dict((await session.execute(
        select(AdminUser.id, AdminUser.username).where(AdminUser.id.in_(ids)))).all()) if ids else {}
    return [AccessRecord(p, names.get(p.granted_by_admin_id), names.get(p.removed_by_admin_id)) for p in periods]


@dataclass
class StudentCard:
    window_explanation = WINDOW_EXPLANATION
    transition_explanation = TRANSITION_EXPLANATION
    workout_types = WORKOUT_LABELS

    user: TelegramUser
    profile: UserProfile | None
    access: AccessStatus
    access_log: list[AccessRecord]
    week: int
    stage: int
    stage_title: str
    last_answer_at: datetime | None  # последняя отметка ученика (max answered_at, только answered_by = 'user')
    assignments: list[Assignment]
    direction_weeks: list[DirectionWeek]  # последние N недель, по убыванию недели
    program_weeks: list[ProgramWeek]
    checklists: list[ChecklistWithLines]  # страница истории, по убыванию даты
    checklists_total: int  # всего выданных чек-листов
    checklist_offset: int  # смещение страницы (после зажатия)
    week_directions: list[DirectionInfo]  # колонки `weekly_results` (Direction.position)
    weekly_results: list[WeekResult]  # недели по убыванию × направления; неделя `week` — «идёт»
    stats: UserStats
    points_total: int
    points_recent: list[PointsLedger]
    achievements: list[UserAchievement]
    surveys: list[SurveyWithAnswers]
    days: list[tuple[date, str]] = field(default_factory=list)  # семь дней недели, как в шапке Mini App
    today: date | None = None
    directions: list[DirectionCard] = field(default_factory=list)
    content: list[ContentDelivery] = field(default_factory=list)


async def _surveys(session: AsyncSession, user_id: int | None = None, stage: int | None = None) -> list[SurveyWithAnswers]:
    stmt = select(Survey).order_by(Survey.stage, Survey.id)
    if user_id is not None:
        stmt = stmt.where(Survey.user_id == user_id)
    if stage is not None:
        stmt = stmt.where(Survey.stage == stage)
    surveys = list((await session.scalars(stmt.execution_options(populate_existing=True))).all())
    if not surveys:
        return []
    given: dict[int, list[SurveyAnswer]] = {}
    for row in await session.scalars(
        select(SurveyAnswer).where(SurveyAnswer.survey_id.in_([s.id for s in surveys])).order_by(SurveyAnswer.id)
        .execution_options(populate_existing=True)
    ):
        given.setdefault(row.survey_id, []).append(row)
    # у ответов без сохранённого текста подписи берутся из формы
    labels = {
        (q.key, o.key): (q.text, o.label) for q, o in await session.execute(
            select(SurveyQuestion, SurveyOption).join(SurveyOption, SurveyOption.question_id == SurveyQuestion.id))
    }
    active = (await session.execute(
        select(SurveyQuestion.key, SurveyQuestion.text).where(
            SurveyQuestion.is_active,
            select(SurveyOption.id).where(SurveyOption.question_id == SurveyQuestion.id, SurveyOption.is_active).exists(),
        ).order_by(SurveyQuestion.position, SurveyQuestion.id)
    )).all()
    result = []
    for survey in surveys:
        rows = given.get(survey.id, [])
        answers = {r.question_key: r.answer for r in rows}
        items: list[tuple[str, str | None]] = []
        for r in rows:
            question, label = labels.get((r.question_key, r.answer), (r.question_key, r.answer))
            items.append((r.question_text or question, r.answer_text or label))
        if survey.status != "completed":
            items += [(text, None) for key, text in active if key not in answers]
        result.append(SurveyWithAnswers(
            survey, answers, items, sum(key in answers for key, _ in active), len(active)))
    return result


async def _recent_points(session: AsyncSession, user_id: int, days: int, tz: str) -> list[PointsLedger]:
    """Начисления последних `days` дней с начислениями: по целым дням, чтобы суммы дней были полными."""
    day = func.coalesce(PointsLedger.report_date, func.date(func.timezone(tz, PointsLedger.created_at)))
    mine = select(PointsLedger.id, day.label("day")).where(PointsLedger.user_id == user_id).subquery()
    latest = select(mine.c.day).distinct().order_by(mine.c.day.desc()).limit(days)
    return list((await session.scalars(
        select(PointsLedger).join(mine, mine.c.id == PointsLedger.id).where(mine.c.day.in_(latest))
        .order_by(PointsLedger.id.desc()))).all())


async def student_card_data(
    session: AsyncSession, user_id: int, now: datetime, *, weeks: int = DEFAULT_WEEKS,
    checklists: int = DEFAULT_CHECKLISTS, point_days: int = POINT_DAYS, checklist_offset: int = 0,
    default_timezone: str = "Europe/Moscow",
) -> StudentCard | None:
    """Всё, что нужно карточке ученика. None — пользователя нет.

    `checklists` — размер страницы истории, `checklist_offset` — смещение; `weeks` зажимается в 1..52.
    """
    user = await session.get(TelegramUser, user_id)
    if user is None:
        return None
    weeks = min(max(weeks, 1), MAX_WEEKS)
    checklists = max(checklists, 1)
    week = await display_week(session, user_id)
    checklists_total = int(await session.scalar(
        select(func.count()).select_from(Checklist).where(Checklist.user_id == user_id)) or 0)
    checklist_offset = min(max(checklist_offset, 0), max(checklists_total - 1, 0) // checklists * checklists)
    recent = list((await session.scalars(
        select(Checklist).where(Checklist.user_id == user_id).order_by(Checklist.report_date.desc())
        .limit(checklists).offset(checklist_offset).execution_options(populate_existing=True)
    )).all())
    lines: dict[int, list[ChecklistLine]] = {}
    if recent:
        for line in (await session.scalars(
            select(ChecklistLine).where(ChecklistLine.checklist_id.in_([c.id for c in recent]))
            .order_by(ChecklistLine.position).execution_options(populate_existing=True)
        )).all():
            lines.setdefault(line.checklist_id, []).append(line)
    last_answer = await session.scalar(
        select(func.max(ChecklistLine.answered_at)).join(Checklist, Checklist.id == ChecklistLine.checklist_id)
        .where(Checklist.user_id == user_id, ChecklistLine.answered_by == "user")
    )
    assignments = list((await session.scalars(
        select(Assignment).where(Assignment.user_id == user_id).order_by(Assignment.id)
        .execution_options(populate_existing=True))).all())
    week_directions, week_results = await weekly_results(session, user_id, week, assignments, weeks=weeks)
    profile = await session.get(UserProfile, user_id)
    today = local_today(now, profile.timezone if profile else default_timezone)
    stats = await user_stats(session, user_id, now)
    progress = await current_week_progress(session, user_id, week)
    return StudentCard(
        user=user,
        profile=profile,
        access=await get_access_status(session, user_id, now=now),
        access_log=await access_records(session, user_id),
        days=await week_strip(session, user_id, today), today=today,
        directions=direction_cards(
            stats.levels, assignments, progress,
            onboarded=bool(profile and profile.onboarding_completed_at),
        ),
        week=week, stage=stage_of(week), stage_title=stage_title(stage_of(week)),
        last_answer_at=last_answer,
        assignments=assignments,
        direction_weeks=list((await session.scalars(
            select(DirectionWeek).where(DirectionWeek.user_id == user_id, DirectionWeek.program_week > week - weeks)
            .order_by(DirectionWeek.program_week.desc(), DirectionWeek.direction_code))).all()),
        program_weeks=list((await session.scalars(
            select(ProgramWeek).where(ProgramWeek.user_id == user_id).order_by(ProgramWeek.program_week.desc())
            .limit(weeks))).all()),
        checklists=[ChecklistWithLines(c, lines.get(c.id, [])) for c in recent],
        checklists_total=checklists_total, checklist_offset=checklist_offset,
        week_directions=week_directions, weekly_results=week_results,
        stats=stats,
        points_total=int(await session.scalar(
            select(func.coalesce(func.sum(PointsLedger.points), 0)).where(PointsLedger.user_id == user_id)) or 0),
        points_recent=await _recent_points(session, user_id, point_days, default_timezone),
        achievements=list((await session.scalars(
            select(UserAchievement).where(UserAchievement.user_id == user_id).order_by(UserAchievement.id))).all()),
        surveys=await _surveys(session, user_id),
        content=list((await session.scalars(
            select(ContentDelivery).where(ContentDelivery.user_id == user_id).order_by(ContentDelivery.id))).all()),
    )


@dataclass
class SurveyRow:
    user_id: int
    username: str | None
    first_name: str | None
    stage: int
    status: str
    created_at: datetime
    completed_at: datetime | None
    answers: dict[str, str]
    items: list[tuple[str, str | None]]
    answered: int
    total: int


async def survey_overview(session: AsyncSession, stage: int | None = None) -> list[SurveyRow]:
    """Опросы всех учеников (этап stage или все этапы): по этапу и дате создания, с ответами."""
    names = {u.id: u for u in (await session.scalars(select(TelegramUser))).all()}
    rows = []
    for item in await _surveys(session, stage=stage):
        s, user = item.survey, names.get(item.survey.user_id)
        rows.append(SurveyRow(
            s.user_id, user.username if user else None, user.first_name if user else None, s.stage, s.status,
            s.created_at, s.completed_at, item.answers, item.items, item.answered, item.total,
        ))
    return rows
