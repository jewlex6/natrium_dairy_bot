"""Ученики для админки (этап 05): список с поиском и фильтром доступа, история доступа, недельные результаты,
демо-метка. Только SQLAlchemy, без aiogram. Данные те же, что видит бот (`display_week`, `week_done_counts`).
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import BigInteger, cast, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import (
    AccessPeriod,
    AdminUser,
    Assignment,
    Checklist,
    ChecklistLine,
    Direction,
    DirectionWeek,
    Level,
    TelegramUser,
    Trainer,
    UserProfile,
)
from natrium.services.access import AccessStatus, GrantResult, access_status_columns, grant_access
from natrium.services.admins import record_change
from natrium.services.path import AssignmentBasis, assignment_basis, current_week_progress
from natrium.services.stats import display_week

ACCESS_FILTERS = ("all", "active", "expired", "none")
DEFAULT_PAGE_SIZE = 50
PROGRAM_WEEK_DAYS = 7


class StudentNotFound(LookupError):
    pass


# --- список учеников ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class StudentRow:
    user: TelegramUser
    access: AccessStatus  # state none|active|expired; ends_at — дата окончания (для active/expired)
    last_answer_at: datetime | None  # последняя отметка ученика (answered_by = 'user')
    week: int  # display_week — неделя из шапки бота
    timezone: str | None = None
    trainer_username: str | None = None
    is_trainer: bool = False  # сам подключён к боту как тренер

    @property
    def is_demo(self) -> bool:
        return bool(self.user.is_demo)


@dataclass(frozen=True)
class StudentList:
    rows: list[StudentRow]
    total: int
    page: int  # после зажатия в допустимые границы
    pages: int
    page_size: int
    q: str
    access: str  # нормализованный фильтр


def normalize_access_filter(access: str | None) -> str:
    return access if access in ACCESS_FILTERS else "all"


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_conditions(q: str) -> list:
    """Условия поиска: имя, фамилия, «имя фамилия», username (с @ или без) и точный Telegram ID."""
    q = (q or "").strip()
    if not q:
        return []
    like = f"%{_like_escape(q.lstrip('@'))}%"
    conds = [
        TelegramUser.username.ilike(like, escape="\\"),
        TelegramUser.first_name.ilike(like, escape="\\"),
        TelegramUser.last_name.ilike(like, escape="\\"),
        func.concat_ws(" ", TelegramUser.first_name, TelegramUser.last_name).ilike(like, escape="\\"),
    ]
    if q.isascii() and q.isdigit() and len(q) <= 18:
        conds.append(TelegramUser.telegram_id == cast(int(q), BigInteger))
    return [or_(*conds)]


async def list_students(
    session: AsyncSession, now: datetime, *, q: str = "", access: str = "all", page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> StudentList:
    q = (q or "").strip()
    access = normalize_access_filter(access)
    page_size = max(1, page_size)
    periods = (
        select(AccessPeriod.user_id, *access_status_columns(now))
        .group_by(AccessPeriod.user_id).subquery()
    )
    base = select(TelegramUser).outerjoin(periods, periods.c.user_id == TelegramUser.id)
    for cond in search_conditions(q):
        base = base.where(cond)
    if access == "active":
        base = base.where(periods.c.active_now.is_(True))
    elif access == "expired":
        base = base.where(periods.c.user_id.is_not(None), periods.c.active_now.is_(False))
    elif access == "none":
        base = base.where(periods.c.user_id.is_(None))
    total = int(await session.scalar(select(func.count()).select_from(base.subquery())) or 0)
    pages = max(1, -(-total // page_size))
    page = min(max(1, page), pages)
    found = (await session.execute(
        base.add_columns(periods.c.active_now, periods.c.last_end, UserProfile.timezone)
        .outerjoin(UserProfile, UserProfile.user_id == TelegramUser.id)
        .order_by(TelegramUser.created_at.desc(), TelegramUser.id.desc())
        .limit(page_size).offset((page - 1) * page_size)
        .execution_options(populate_existing=True)
    )).all()
    user_ids = [row[0].id for row in found]
    last_answers = await last_user_answers(session, user_ids)
    trainer_ids = {row[0].trainer_id for row in found if row[0].trainer_id is not None}
    trainers = dict((await session.execute(
        select(Trainer.id, Trainer.username).where(Trainer.id.in_(trainer_ids))
    )).all()) if trainer_ids else {}
    trainer_telegram_ids = set((await session.scalars(
        select(Trainer.telegram_id).where(Trainer.telegram_id.in_([row[0].telegram_id for row in found]))
    )).all()) if found else set()
    rows = []
    for user, active_now, last_end, timezone in found:
        if last_end is None:
            status = AccessStatus("none", None)
        else:
            status = AccessStatus("active" if active_now else "expired", last_end)
        rows.append(StudentRow(
            user, status, last_answers.get(user.id), await display_week(session, user.id), timezone,
            trainers.get(user.trainer_id), user.telegram_id in trainer_telegram_ids,
        ))
    return StudentList(rows, total, page, pages, page_size, q, access)


async def last_user_answers(session: AsyncSession, user_ids: list[int]) -> dict[int, datetime]:
    """Последняя отметка ученика: max(answered_at) только answered_by='user' (системные `missed` не считаются)."""
    if not user_ids:
        return {}
    rows = (await session.execute(
        select(Checklist.user_id, func.max(ChecklistLine.answered_at))
        .join(Checklist, Checklist.id == ChecklistLine.checklist_id)
        .where(Checklist.user_id.in_(user_ids), ChecklistLine.answered_by == "user",
               ChecklistLine.answered_at.is_not(None))
        .group_by(Checklist.user_id)
    )).all()
    return {uid: at for uid, at in rows}


# --- демо-метка ---------------------------------------------------------------------------------------------

async def set_demo_flag(session: AsyncSession, user_id: int, value: bool) -> bool:
    """Явно ставит значение метки (идемпотентно). Коммит — на вызывающем."""
    result = await session.execute(
        update(TelegramUser).where(TelegramUser.id == user_id).values(is_demo=bool(value)).returning(TelegramUser.id)
    )
    if result.scalar_one_or_none() is None:
        raise StudentNotFound(f"Ученик {user_id} не найден")
    return bool(value)


# --- история доступа ----------------------------------------------------------------------------------------

async def grant_student_access(
    session: AsyncSession, *, user_id: int, request_key: str, now: datetime, days: int, admin_id: int,
) -> GrantResult:
    result = await grant_access(
        session, user_id=user_id, request_key=request_key, now=now, days=days, admin_id=admin_id,
    )
    if result.created:
        record_change(
            session, actor_id=admin_id, action=f"access.{result.period.kind}",
            object_key=result.period.id, now=now, user_id=user_id,
        )
    return result


@dataclass(frozen=True)
class AccessLogRow:
    period_id: int
    created_at: datetime  # когда выдали
    admin_username: str | None  # кто; None — «система / CLI»
    kind: str  # grant | extend | renew
    days: int
    starts_at: datetime
    ends_at: datetime


async def access_log(session: AsyncSession, user_id: int) -> list[AccessLogRow]:
    """Периоды доступа ученика с именем админа, новые сверху."""
    rows = (await session.execute(
        select(AccessPeriod, AdminUser.username)
        .outerjoin(AdminUser, AdminUser.id == AccessPeriod.granted_by_admin_id)
        .where(AccessPeriod.user_id == user_id)
        .order_by(AccessPeriod.created_at.desc(), AccessPeriod.id.desc())
    )).all()
    return [
        AccessLogRow(p.id, p.created_at, name, p.kind, p.days, p.starts_at, p.ends_at) for p, name in rows
    ]


# --- недельные результаты по направлениям ------------------------------------------------------------------

@dataclass(frozen=True)
class DirectionInfo:
    code: str
    emoji: str
    title: str


@dataclass(frozen=True)
class WeekCell:
    """Результат одного направления за неделю. `current=True` — неделя ещё идёт, числа считаются «живыми»."""

    direction_code: str
    level_title: str
    level_position: int | None
    done: int
    per_week: int  # цель недели ученика («5 из 6»)
    target: int  # цель уровня
    success: bool | None  # None — неделя идёт
    plan_b: bool
    accelerated: bool
    is_return: bool
    outcome: str | None
    current: bool
    basis: AssignmentBasis | None = None
    workout_progress_text: str = ""


@dataclass(frozen=True)
class WeekResult:
    week: int
    current: bool  # неделя = display_week (идёт)
    cells: list[WeekCell | None]  # в порядке `directions` (Direction.position); None — нет задания в направлении
    days_issued: int  # выдано чек-листов
    days_completed: int  # заполнено дней
    days_total: int = PROGRAM_WEEK_DAYS


async def weekly_results(
    session: AsyncSession, user_id: int, week: int, assignments: list[Assignment], *, weeks: int = 8,
) -> tuple[list[DirectionInfo], list[WeekResult]]:
    """Закрытые недели берут сохранённый итог; текущая показывает зачёт и действующие условия недели."""
    directions = list((await session.scalars(select(Direction).order_by(Direction.position))).all())
    infos = [DirectionInfo(d.code, d.emoji, d.title) for d in directions]
    by_id = {a.id: a for a in assignments}
    closed = list((await session.scalars(
        select(DirectionWeek).where(
            DirectionWeek.user_id == user_id, DirectionWeek.done.is_not(None),
            DirectionWeek.program_week > week - weeks, DirectionWeek.program_week <= week,
        ).execution_options(populate_existing=True)
    )).all())
    cells: dict[tuple[int, str], WeekCell] = {}
    for dw in closed:
        a = by_id.get(dw.assignment_id)
        title = a.level_snapshot.get("title", dw.level_key) if a is not None else dw.level_key
        cells[(dw.program_week, dw.direction_code)] = WeekCell(
            dw.direction_code, title, dw.level_position, dw.done or 0, dw.per_week, dw.target, bool(dw.success),
            dw.plan_b, dw.accelerated, dw.is_return, dw.outcome, False, assignment_basis(a, dw) if a else None,
        )
    live = await current_week_progress(session, user_id, week, assignments)
    level_ids = {row.assignment.level_id for row in live if row.week is None}
    positions = dict((await session.execute(
        select(Level.id, Level.position).where(Level.id.in_(level_ids))
    )).all()) if level_ids else {}
    for row in live:
        a, basis = row.assignment, row.basis
        if (week, a.direction_code) in cells:
            continue
        cells[(week, a.direction_code)] = WeekCell(
            a.direction_code, basis.title, row.week.level_position if row.week else positions.get(a.level_id),
            row.credited, basis.per_week, basis.target, None, basis.plan_b, basis.accelerated,
            row.week.is_return if row.week else a.return_of_assignment_id is not None, None, True, basis,
            row.workout_progress_text,
        )
    week_numbers = sorted({w for w, _ in cells} | {week}, reverse=True)
    totals = {w: (n, c) for w, n, c in (await session.execute(
        select(Checklist.program_week, func.count(), func.count().filter(Checklist.completed_at.is_not(None)))
        .where(Checklist.user_id == user_id, Checklist.program_week.in_(week_numbers))
        .group_by(Checklist.program_week)
    )).all()}
    results = [
        WeekResult(
            w, w == week,
            [cells.get((w, d.code)) for d in infos], *totals.get(w, (0, 0)),
        )
        for w in week_numbers
    ]
    return infos, results
