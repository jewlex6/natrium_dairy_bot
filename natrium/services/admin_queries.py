"""Источники данных для админки (этап 05): карточка ученика и обзор опросов. Только чтение, без aiogram.

Все данные берутся из PostgreSQL и переживают перезапуск. Проценты — те же `UserStats`, что показывает бот
(`services/stats.py`), поэтому расхождений между ботом и админкой нет.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import (
    AccessPeriod,
    AdminAiCall,
    Assignment,
    Checklist,
    ChecklistLine,
    ContentDelivery,
    DiaryAnalysisUsage,
    DirectionWeek,
    PointsLedger,
    ProgramWeek,
    Survey,
    SurveyAnswer,
    TelegramUser,
    UserAchievement,
    UserProfile,
)
from natrium.services.access import AccessStatus, access_history, get_access_status
from natrium.services.admin_students import AccessLogRow, DirectionInfo, WeekResult, access_log, weekly_results
from natrium.services.progression_rules import stage_of, stage_title
from natrium.services.path import TRANSITION_EXPLANATION
from natrium.services.stats import WINDOW_EXPLANATION, UserStats, display_week, user_stats
from natrium.services.workouts import WORKOUT_LABELS

DEFAULT_WEEKS = 8
DEFAULT_CHECKLISTS = 14  # размер страницы истории чек-листов
MAX_WEEKS = 52
DEFAULT_POINTS = 20


@dataclass(frozen=True)
class AiUsageRow:
    kind: str
    state: str
    model: str
    calls: int
    priced_calls: int
    known_cost: Decimal | None


@dataclass(frozen=True)
class AiUsageReport:
    attempts: int
    rows: list[AiUsageRow]
    successes: int | None
    unpriced_calls: int
    known_cost: Decimal | None
    budget: Decimal | None

    @property
    def budget_reached(self) -> bool:
        return self.budget is not None and self.known_cost is not None and self.known_cost >= self.budget


async def ai_usage_report(session: AsyncSession, day: date, budget: Decimal | None) -> AiUsageReport:
    # Квота считает принятые операции. Одна операция может требовать нескольких вызовов AI.
    attempts = await session.scalar(select(func.sum(DiaryAnalysisUsage.count)).where(DiaryAnalysisUsage.day == day))
    dimensions = (AdminAiCall.kind, AdminAiCall.state, AdminAiCall.model)
    grouped = (await session.execute(
        select(*dimensions, func.count(), func.count(AdminAiCall.cost_usd), func.sum(AdminAiCall.cost_usd))
        .where(AdminAiCall.day == day).group_by(*dimensions).order_by(*dimensions)
    )).all()
    rows = [AiUsageRow(*group) for group in grouped]
    known = [row.known_cost for row in rows if row.known_cost is not None]
    return AiUsageReport(
        attempts=attempts or 0,
        rows=rows,
        successes=sum(row.calls for row in rows if row.state == "succeeded") if rows else None,
        unpriced_calls=sum(row.calls - row.priced_calls for row in rows),
        known_cost=sum(known, Decimal(0)) if known else None,
        budget=budget,
    )


@dataclass
class ChecklistWithLines:
    checklist: Checklist
    lines: list[ChecklistLine]


@dataclass
class SurveyWithAnswers:
    survey: Survey
    answers: dict[str, str]  # question_key → answer


@dataclass
class StudentCard:
    window_explanation = WINDOW_EXPLANATION
    transition_explanation = TRANSITION_EXPLANATION
    workout_types = WORKOUT_LABELS

    user: TelegramUser
    profile: UserProfile | None
    access: AccessStatus
    access_periods: list[AccessPeriod]
    access_log: list[AccessLogRow]  # те же периоды с именем админа (None — система / CLI), новые сверху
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
    content: list[ContentDelivery] = field(default_factory=list)


async def _surveys(session: AsyncSession, user_id: int | None = None, stage: int | None = None) -> list[SurveyWithAnswers]:
    stmt = select(Survey).order_by(Survey.stage, Survey.id)
    if user_id is not None:
        stmt = stmt.where(Survey.user_id == user_id)
    if stage is not None:
        stmt = stmt.where(Survey.stage == stage)
    surveys = list((await session.scalars(stmt.execution_options(populate_existing=True))).all())
    answers: dict[int, dict[str, str]] = {}
    if surveys:
        for sid, key, answer in (await session.execute(
            select(SurveyAnswer.survey_id, SurveyAnswer.question_key, SurveyAnswer.answer)
            .where(SurveyAnswer.survey_id.in_([s.id for s in surveys])).order_by(SurveyAnswer.id)
        )).all():
            answers.setdefault(sid, {})[key] = answer
    return [SurveyWithAnswers(s, answers.get(s.id, {})) for s in surveys]


async def student_card_data(
    session: AsyncSession, user_id: int, now: datetime, *, weeks: int = DEFAULT_WEEKS,
    checklists: int = DEFAULT_CHECKLISTS, points: int = DEFAULT_POINTS, checklist_offset: int = 0,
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
    return StudentCard(
        user=user,
        profile=await session.get(UserProfile, user_id),
        access=await get_access_status(session, user_id, now=now),
        access_periods=await access_history(session, user_id),
        access_log=await access_log(session, user_id),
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
        stats=await user_stats(session, user_id, now),
        points_total=int(await session.scalar(
            select(func.coalesce(func.sum(PointsLedger.points), 0)).where(PointsLedger.user_id == user_id)) or 0),
        points_recent=list((await session.scalars(
            select(PointsLedger).where(PointsLedger.user_id == user_id)
            .order_by(PointsLedger.id.desc()).limit(points))).all()),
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


async def survey_overview(session: AsyncSession, stage: int | None = None) -> list[SurveyRow]:
    """Опросы всех учеников (этап stage или все этапы): по этапу и дате создания, с ответами."""
    names = {u.id: u for u in (await session.scalars(select(TelegramUser))).all()}
    rows = []
    for item in await _surveys(session, stage=stage):
        s, user = item.survey, names.get(item.survey.user_id)
        rows.append(SurveyRow(
            s.user_id, user.username if user else None, user.first_name if user else None, s.stage, s.status,
            s.created_at, s.completed_at, item.answers,
        ))
    return rows
