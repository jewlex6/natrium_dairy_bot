"""Люди для админки: три вкладки «Пользователи», «Ученики», «Истёк доступ», недельные результаты, демо-метка.
Только SQLAlchemy, без aiogram. Данные те же, что видит бот (`display_week`, `week_done_counts`).
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import BigInteger, cast, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, Checklist, Direction, DirectionWeek, Level, TelegramUser, Trainer
from natrium.services.access import access_states
from natrium.services.path import AssignmentBasis, assignment_basis, current_week_progress
from natrium.services.progression_rules import week_goal

# «Пользователи» — открыли бота и не ученики (в том числе убранные вручную), «Ученики» — доступ есть,
# «Истёк доступ» — только вышедшая дата.
TABS = ("users", "students", "expired")
DEFAULT_PAGE_SIZE = 50
PROGRAM_WEEK_DAYS = 7


class StudentNotFound(LookupError):
    pass


# --- списки --------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PersonRow:
    user: TelegramUser
    state: str  # none | active | expired | removed
    since: datetime | None  # начало последнего периода
    ends_at: datetime | None  # None у действующего доступа — бессрочно
    is_trainer: bool = False  # сам подключён к боту как тренер
    has_progress: bool = False  # получал хотя бы один чек-лист

    @property
    def is_demo(self) -> bool:
        return bool(self.user.is_demo)

    @property
    def name(self) -> str | None:
        """Имя без username: у человека без имени строка говорит об этом сама."""
        return " ".join(part for part in (self.user.first_name, self.user.last_name) if part) or None


@dataclass(frozen=True)
class PeopleList:
    rows: list[PersonRow]
    counts: dict[str, int]  # по вкладкам, с учётом поиска
    total: int
    page: int  # после зажатия в допустимые границы
    pages: int
    q: str
    tab: str


def normalize_tab(tab: str | None) -> str:
    return tab if tab in TABS else "users"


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


def _tab_condition(states, tab: str):
    if tab == "students":
        return states.c.state == "active"
    if tab == "expired":
        return states.c.state == "expired"
    return or_(states.c.user_id.is_(None), states.c.state == "removed")


def _order(states, tab: str) -> list:
    first = states.c.ends_at.desc() if tab == "expired" else TelegramUser.created_at.desc()
    return [first, TelegramUser.id.desc()]


async def list_people(
    session: AsyncSession, now: datetime, *, q: str = "", tab: str = "users", page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> PeopleList:
    """Страница вкладки и счётчики всех трёх. Число запросов не зависит от числа строк."""
    q, tab, page_size = (q or "").strip(), normalize_tab(tab), max(1, page_size)
    states = access_states(now)
    joined = select(TelegramUser).outerjoin(states, states.c.user_id == TelegramUser.id).where(*search_conditions(q))
    counts = {}
    for name in TABS:
        stmt = joined.where(_tab_condition(states, name))
        counts[name] = int(await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    total = counts[tab]
    pages = max(1, -(-total // page_size))
    page = min(max(1, page), pages)
    found = (await session.execute(
        joined.where(_tab_condition(states, tab))
        .add_columns(states.c.state, states.c.starts_at, states.c.ends_at)
        .order_by(*_order(states, tab)).limit(page_size).offset((page - 1) * page_size)
        .execution_options(populate_existing=True)
    )).all()
    ids = [row[0].id for row in found]
    trainers = set((await session.scalars(
        select(Trainer.telegram_id).where(Trainer.telegram_id.in_([row[0].telegram_id for row in found]))
    )).all()) if found else set()
    progress = set((await session.scalars(
        select(Checklist.user_id).where(Checklist.user_id.in_(ids)).distinct()
    )).all()) if found else set()
    rows = [
        PersonRow(user, state or "none", since, ends_at, user.telegram_id in trainers, user.id in progress)
        for user, state, since, ends_at in found
    ]
    return PeopleList(rows, counts, total, page, pages, q, tab)


async def locate_person(
    session: AsyncSession, now: datetime, user_id: int, *, q: str = "", page_size: int = DEFAULT_PAGE_SIZE,
) -> tuple[str, int, str] | None:
    """(вкладка, страница, поиск) строки человека; поиск отбрасывается, если человек в него не попадает."""
    states = access_states(now)
    row = (await session.execute(
        select(TelegramUser.id, states.c.state).outerjoin(states, states.c.user_id == TelegramUser.id)
        .where(TelegramUser.id == user_id)
    )).first()
    if row is None:
        return None
    tab = {"active": "students", "expired": "expired"}.get(row.state, "users")
    for query in ([q.strip()] if q.strip() else []) + [""]:
        ranked = select(
            TelegramUser.id, func.row_number().over(order_by=_order(states, tab)).label("place"),
        ).outerjoin(states, states.c.user_id == TelegramUser.id).where(
            _tab_condition(states, tab), *search_conditions(query),
        ).subquery()
        place = await session.scalar(select(ranked.c.place).where(ranked.c.id == user_id))
        if place is not None:
            return tab, (place - 1) // max(1, page_size) + 1, query
    return tab, 1, ""


# --- демо-метка ---------------------------------------------------------------------------------------------

async def set_demo_flag(session: AsyncSession, user_id: int, value: bool) -> bool:
    """Явно ставит значение метки (идемпотентно). Коммит — на вызывающем."""
    result = await session.execute(
        update(TelegramUser).where(TelegramUser.id == user_id).values(is_demo=bool(value)).returning(TelegramUser.id)
    )
    if result.scalar_one_or_none() is None:
        raise StudentNotFound(f"Ученик {user_id} не найден")
    return bool(value)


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
    days_total: int = PROGRAM_WEEK_DAYS  # без выпавших из-за сбоя
    excused: tuple[date, ...] = ()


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
    excused: dict[int, list[date]] = {}
    for w, day in (await session.execute(
        select(Checklist.program_week, Checklist.report_date)
        .where(Checklist.user_id == user_id, Checklist.excused_reason.is_not(None))
        .order_by(Checklist.report_date)
    )).all():
        excused.setdefault(w, []).append(day)
    cells: dict[tuple[int, str], WeekCell] = {}
    for dw in closed:
        a = by_id.get(dw.assignment_id)
        title = a.level_snapshot.get("title", dw.level_key) if a is not None else dw.level_key
        cells[(dw.program_week, dw.direction_code)] = WeekCell(
            dw.direction_code, title, dw.level_position, dw.done or 0,
            dw.per_week if dw.outcome == "excused"
            else week_goal(dw.per_week, PROGRAM_WEEK_DAYS - len(excused.get(dw.program_week, ()))),
            dw.target, bool(dw.success),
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
            PROGRAM_WEEK_DAYS - len(excused.get(w, ())), tuple(excused.get(w, ())),
        )
        for w in week_numbers
    ]
    return infos, results
