"""Статистика ученика и календарь месяца (этап 04, фаза B). ОБЩИЙ источник для бота и админки.

Правила (demo-decisions «Статистика»):
  * окно N — последние N закрытых отчётных дней (`closed_at IS NOT NULL`, по report_date по убыванию);
  * «действительный» день — доставленный (`sent_at` или `message_id` заданы) и с обязательными строками;
    недоставленные и дни без обязательных строк исключаются из обоих процентов;
  * заполнение = заполненные дни (`completed_at`) / действительные дни окна;
  * выполнение направления = строки `done` / возможности. Возможность — строка задания (daily, weekly_planned)
    закрытого дня, кроме ответа `postponed` (перенос уезжает на следующий день); внеплановая `weekly_offplan`
    входит, только если отмечена `done`;
  * открытые дни в проценты не входят и видны в календаре как ⏳.
Календарь и проценты считаются из одних и тех же записей дня (`DayRecord`). Сервис только читает.
"""

import calendar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Checklist, ChecklistLine, Direction, StreakDay, UserProfile
from natrium.services.path import DirectionPath, direction_paths
from natrium.services.rewards import rewards_overview
from natrium.services.schedule import local_today

WINDOWS = (7, 28, 30)
WINDOW_EXPLANATION = (
    "Окна берут последние закрытые отчётные дни. Из расчёта исключаются недоставленные дни "
    "и дни без обязательных строк. Заполнение — доля оставшихся дней, в которые ответили "
    "на все обязательные строки. Ответ «Не сегодня» тоже заполняет строку.",
    "Выполнение — отметки «Сделано» из всех возможностей. Перенос убирает строку из исходного дня. "
    "Строка на новой дате учитывается по условиям того дня. Внеплановая строка входит только с отметкой "
    "«Сделано». При пустом знаменателе доля не показывается.",
    "В этих процентах учитывается факт «Сделано». Для недельного зачёта на полной цели 2+1 "
    "засчитываются до двух силовых и до одной другой активности. На Плане Б и при сниженной частоте "
    "достаточно общего числа отметок.",
)

# Календарь: значки и их смысл (легенда — bot_texts `stats.legend`).
CAL_PERFECT, CAL_PART, CAL_FILLED, CAL_EMPTY, CAL_FROZEN, CAL_OPEN, CAL_NONE = "🟩", "🟨", "🟦", "⬜", "❄️", "⏳", "▫️"
CAL_ORDER = (CAL_PERFECT, CAL_PART, CAL_FILLED, CAL_EMPTY, CAL_FROZEN, CAL_OPEN)
MONTHS_NOMINATIVE = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)


async def display_week(session: AsyncSession, user_id: int) -> int:
    """Номер программной недели для показа. Последняя выданная неделя M; M + 1 — только когда все 7 её дней закрыты.

    `progression.effective_week` — неделя вступления решений: она переходит на M + 1 уже после первого закрытого дня
    недели M, поэтому для шапки экранов и мини-челленджа не подходит.
    """
    last = await session.scalar(select(func.max(Checklist.program_week)).where(Checklist.user_id == user_id))
    if not last:
        return 1
    total, last_day, open_n = (await session.execute(
        select(func.count(), func.max(Checklist.week_day), func.count().filter(Checklist.closed_at.is_(None)))
        .where(Checklist.user_id == user_id, Checklist.program_week == last)
    )).one()
    return last + 1 if total and last_day == 7 and open_n == 0 else last


def percent(part: int, whole: int) -> int:
    """Целый процент (округление half-up); 0 при пустом знаменателе."""
    return (part * 200 + whole) // (whole * 2) if whole else 0


@dataclass(frozen=True)
class DayRecord:
    checklist_id: int
    report_date: date
    closed: bool
    delivered: bool
    has_required: bool
    filled: bool  # заполнен в смысле серии: completed_at и есть обязательные строки
    frozen: bool  # streak_days.status = frozen
    opportunities: dict[str, int]  # направление → возможности
    done: dict[str, int]  # направление → выполнено

    @property
    def valid(self) -> bool:
        return self.closed and self.delivered and self.has_required

    @property
    def total_done(self) -> int:
        return sum(self.done.values())

    @property
    def total_opportunities(self) -> int:
        return sum(self.opportunities.values())


def calendar_symbol(day: DayRecord | None) -> str:
    """Значок дня календаря из тех же данных, что и проценты."""
    if day is None:
        return CAL_NONE
    if not day.closed:
        return CAL_OPEN
    if day.frozen:
        return CAL_FROZEN
    if not day.valid:
        return CAL_NONE
    if day.total_done > 0:
        return CAL_PERFECT if day.total_done >= day.total_opportunities else CAL_PART
    return CAL_FILLED if day.filled else CAL_EMPTY


async def _load_days(
    session: AsyncSession, user_id: int, *, start: date | None = None, end: date | None = None,
    closed_only: bool = False, limit: int | None = None,
) -> list[DayRecord]:
    stmt = select(Checklist).where(Checklist.user_id == user_id).order_by(Checklist.report_date.desc())
    if start is not None:
        stmt = stmt.where(Checklist.report_date >= start)
    if end is not None:
        stmt = stmt.where(Checklist.report_date <= end)
    if closed_only:
        stmt = stmt.where(Checklist.closed_at.is_not(None))
    if limit is not None:
        stmt = stmt.limit(limit)
    checklists = list((await session.scalars(stmt.execution_options(populate_existing=True))).all())
    if not checklists:
        return []
    ids = [c.id for c in checklists]
    lines_by: dict[int, list[ChecklistLine]] = {}
    for line in (await session.scalars(
        select(ChecklistLine).where(ChecklistLine.checklist_id.in_(ids)).order_by(ChecklistLine.position)
        .execution_options(populate_existing=True)
    )).all():
        lines_by.setdefault(line.checklist_id, []).append(line)
    frozen = set((await session.scalars(
        select(StreakDay.checklist_id).where(StreakDay.checklist_id.in_(ids), StreakDay.status == "frozen")
    )).all())
    records = []
    for c in checklists:
        opportunities: dict[str, int] = {}
        done: dict[str, int] = {}
        lines = lines_by.get(c.id, [])
        for line in lines:
            if line.kind == "weekly_offplan":
                count = line.answer == "done"
            else:
                count = line.answer != "postponed"
            if count:
                opportunities[line.direction_code] = opportunities.get(line.direction_code, 0) + 1
            if line.answer == "done":
                done[line.direction_code] = done.get(line.direction_code, 0) + 1
        has_required = any(line.required for line in lines)
        records.append(DayRecord(
            checklist_id=c.id, report_date=c.report_date, closed=c.closed_at is not None,
            delivered=c.sent_at is not None or c.message_id is not None, has_required=has_required,
            filled=c.completed_at is not None and has_required, frozen=c.id in frozen,
            opportunities=opportunities, done=done,
        ))
    return records


# --- окна -------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class DirectionStat:
    code: str
    emoji: str
    title: str
    done: int
    opportunities: int

    @property
    def percent(self) -> int:
        return percent(self.done, self.opportunities)


@dataclass(frozen=True)
class WindowStats:
    size: int
    closed_days: int  # закрытых дней в окне (в том числе недействительных)
    valid_days: int
    filled_days: int
    directions: list[DirectionStat] = field(default_factory=list)

    @property
    def fill_percent(self) -> int:
        return percent(self.filled_days, self.valid_days)


def window_from_days(days: list[DayRecord], size: int, directions: list[Direction]) -> WindowStats:
    valid = [d for d in days if d.valid]
    stats = [
        DirectionStat(
            d.code, d.emoji, d.title, sum(x.done.get(d.code, 0) for x in valid),
            sum(x.opportunities.get(d.code, 0) for x in valid),
        )
        for d in directions
    ]
    return WindowStats(size, len(days), len(valid), sum(1 for d in valid if d.filled), stats)


@dataclass(frozen=True)
class UserStats:
    streak: int
    best_streak: int
    freezes: int
    points: int  # заработано всего: от этой суммы зависит статус
    available_points: int  # за вычетом покупок
    status_key: str
    status_title: str
    next_status_title: str | None
    next_status_points: int | None
    levels: list[DirectionPath]
    w7: WindowStats
    w28: WindowStats
    w30: WindowStats

    @property
    def windows(self) -> tuple[WindowStats, ...]:
        return self.w7, self.w28, self.w30

    @property
    def points_to_next(self) -> int | None:
        return None if self.next_status_points is None else max(self.next_status_points - self.points, 0)


async def user_stats(session: AsyncSession, user_id: int, now: datetime) -> UserStats:
    """Серия, очки, статус, уровни и окна последних 7, 28 и 30 закрытых отчётных дней."""
    overview = await rewards_overview(session, user_id)
    directions = list((await session.scalars(select(Direction).order_by(Direction.position))).all())
    days = await _load_days(session, user_id, closed_only=True, limit=max(WINDOWS))
    w7, w28, w30 = (window_from_days(days[:size], size, directions) for size in WINDOWS)
    return UserStats(
        streak=overview.streak, best_streak=overview.best_streak, freezes=overview.freezes, points=overview.points,
        available_points=overview.available_points,
        status_key=overview.status_key, status_title=overview.status_title,
        next_status_title=overview.next_status_title, next_status_points=overview.next_status_points,
        levels=await direction_paths(session, user_id),
        w7=w7, w28=w28, w30=w30,
    )


async def week_strip(session: AsyncSession, user_id: int, today: date) -> list[tuple[date, str]]:
    """Семь дней текущей календарной недели для шапки главной: done | frozen | today | missed | future | off."""
    monday = today - timedelta(days=today.weekday())
    by_date = {
        d.report_date: d for d in await _load_days(session, user_id, start=monday, end=monday + timedelta(days=6))
    }
    waiting = any(day < today and not record.closed for day, record in by_date.items())
    result = []
    for offset in range(7):
        day = monday + timedelta(days=offset)
        record = by_date.get(day)
        if day == today:
            # Утренний чек-лист относится к вчерашнему дню: пока он открыт, «сейчас» стоит на нём.
            state = "future" if waiting else "today"
        elif day > today:
            state = "future"
        elif record is None:
            state = "off"
        elif not record.closed:
            state = "today"  # день ещё ждёт отметки
        elif record.frozen:
            state = "frozen"
        elif not record.valid:
            state = "off"
        else:
            state = "done" if record.filled or record.total_done > 0 else "missed"
        result.append((day, state))
    return result


# --- календарь месяца ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class CalendarCell:
    day: date | None  # None — клетка вне месяца
    symbol: str


@dataclass(frozen=True)
class MonthCalendar:
    year: int
    month: int
    weeks: list[list[CalendarCell]]
    first_month: tuple[int, int]
    last_month: tuple[int, int]
    counts: dict[str, int]

    @property
    def title(self) -> str:
        return f"{MONTHS_NOMINATIVE[self.month - 1]} {self.year}"

    @property
    def prev_month(self) -> tuple[int, int] | None:
        prev = (self.year, self.month - 1) if self.month > 1 else (self.year - 1, 12)
        return prev if prev >= self.first_month else None

    @property
    def next_month(self) -> tuple[int, int] | None:
        nxt = (self.year, self.month + 1) if self.month < 12 else (self.year + 1, 1)
        return nxt if nxt <= self.last_month else None


async def month_calendar(session: AsyncSession, user_id: int, year: int, month: int, now: datetime) -> MonthCalendar:
    """Сетка пн–вс по локальному report_date. Месяц зажимается между месяцем первого чек-листа и текущим."""
    tz = (await session.scalar(select(UserProfile.timezone).where(UserProfile.user_id == user_id))) or "Europe/Moscow"
    today = local_today(now, tz)
    first_date = await session.scalar(select(func.min(Checklist.report_date)).where(Checklist.user_id == user_id))
    last_date = await session.scalar(select(func.max(Checklist.report_date)).where(Checklist.user_id == user_id))
    first_month = ((first_date or today).year, (first_date or today).month)
    last_month = max((today.year, today.month), ((last_date or today).year, (last_date or today).month))
    year, month = min(max((year, month), first_month), last_month)
    start, end = date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    by_date = {d.report_date: d for d in await _load_days(session, user_id, start=start, end=end)}
    weeks: list[list[CalendarCell]] = []
    counts: dict[str, int] = {}
    for week in calendar.Calendar(firstweekday=0).monthdatescalendar(year, month):
        row = []
        for day in week:
            if day.month != month:
                row.append(CalendarCell(None, CAL_NONE))
                continue
            symbol = calendar_symbol(by_date.get(day))
            counts[symbol] = counts.get(symbol, 0) + 1
            row.append(CalendarCell(day, symbol))
        weeks.append(row)
    return MonthCalendar(year, month, weeks, first_month, last_month, counts)
