"""Чистые функции дат и расписания чек-листа. Без БД и без чтения системного времени.

Термины (см. docs/natrium/demo-decisions.md):
  * отчётный день R — локальная дата в шапке чек-листа;
  * evening_today: чек-лист за R приходит в R, дедлайн R+1 12:00 (локально);
  * morning_yesterday: чек-лист за R приходит в R+1, дедлайн — конец дня доставки, (R+2) 00:00.
Все moments наружу — aware UTC; локальные границы считаются по часовому поясу чек-листа.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

EVENING = "evening_today"
MORNING = "morning_yesterday"
MODES = (MORNING, EVENING)

FIRST_LEAD = timedelta(minutes=60)  # первый чек-лист — только если до слота не меньше часа
REMINDER_DELAY = timedelta(hours=2)
REMINDER_LATEST = time(23, 0)  # включительно, по локальному времени дня доставки
TIME_RANGES = {EVENING: (time(12, 0), time(23, 59)), MORNING: (time(3, 0), time(13, 59))}
MAX_PLAN_STEPS = 14


def zone(tz: str) -> ZoneInfo:
    return ZoneInfo(tz)


def valid_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return bool(name)


def local_today(now: datetime, tz: str) -> date:
    return now.astimezone(zone(tz)).date()


def local_dt(day: date, at: time, tz: str) -> datetime:
    """Локальные дата и время → aware UTC."""
    return datetime.combine(day, at.replace(second=0, microsecond=0), tzinfo=zone(tz)).astimezone(UTC)


def delivery_date(report_date: date, mode: str) -> date:
    return report_date if mode == EVENING else report_date + timedelta(days=1)


def slot_for(report_date: date, mode: str, checklist_time: time, tz: str) -> datetime:
    """Момент доставки чек-листа за report_date."""
    return local_dt(delivery_date(report_date, mode), checklist_time, tz)


def deadline_for(report_date: date, mode: str, tz: str) -> datetime:
    """Момент закрытия отметок: now >= deadline — уже закрыто."""
    if mode == EVENING:
        return local_dt(report_date + timedelta(days=1), time(12, 0), tz)
    return local_dt(report_date + timedelta(days=2), time(0, 0), tz)


def night_ending_on(report_date: date, mode: str) -> date:
    """Утро, которым кончается ночь для строк report_scope=night."""
    return report_date if mode == EVENING else report_date + timedelta(days=1)


def time_allowed(mode: str, at: time) -> bool:
    lo, hi = TIME_RANGES[mode]
    return lo <= at.replace(second=0, microsecond=0) <= hi


def time_range_text(mode: str) -> str:
    lo, hi = TIME_RANGES[mode]
    return f"{format_time(lo)}–{format_time(hi)}"


def format_time(at: time) -> str:
    """Без ведущего нуля в часах: 7:00, 23:00."""
    return f"{at.hour}:{at.minute:02d}"


_TIME_RE = re.compile(r"^\s*([0-9]{1,2})(?:\s*[:.\s]\s*([0-9]{1,2}))?\s*$")


def parse_time(raw: str) -> time | None:
    """«8:30», «08:30», «8.30», «8 30», «21» → time; иначе None."""
    m = _TIME_RE.match(raw or "")
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if m.group(2) is not None and len(m.group(2)) != 2:
        return None
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def first_report_date(now: datetime, mode: str, checklist_time: time, tz: str) -> date:
    """Отчётная дата ближайшего слота, до которого осталось не меньше 60 минут (ровно 60 подходит)."""
    report = local_today(now, tz) - timedelta(days=2)
    while slot_for(report, mode, checklist_time, tz) - now < FIRST_LEAD:
        report += timedelta(days=1)
    return report


ReminderAction = Literal["wait", "send", "skip"]


def reminder_due_at(sent_at: datetime, tz: str) -> datetime | None:
    """Когда пора напомнить; None — до 23:00 дня доставки уже не успеть (будет skipped)."""
    due = sent_at + REMINDER_DELAY
    local_sent = sent_at.astimezone(zone(tz))
    cutoff = local_dt(local_sent.date(), REMINDER_LATEST, tz)
    return due if due <= cutoff else None


def reminder_action(sent_at: datetime, tz: str, deadline_at: datetime, now: datetime) -> ReminderAction:
    """wait — рано; send — можно отправить; skip — отправлять уже нельзя (23:00 или дедлайн прошли)."""
    due = reminder_due_at(sent_at, tz)
    if due is None or now >= deadline_at:
        return "skip"
    cutoff = local_dt(sent_at.astimezone(zone(tz)).date(), REMINDER_LATEST, tz)
    if now > cutoff:
        return "skip"
    return "send" if now >= due else "wait"


@dataclass(frozen=True)
class Plan:
    """Результат алгоритма следующей отчётной даты."""

    action: Literal["issue", "wait"]  # issue — выдать сейчас, wait — ещё рано (slot — ближайший слот)
    report_date: date
    slot: datetime
    deadline: datetime


def plan_next(
    *,
    now: datetime,
    last_report_date: date | None,
    program_start_date: date | None,
    mode: str,
    checklist_time: time,
    tz: str,
    access_at: Callable[[datetime], bool],
) -> Plan | None:
    """Единый алгоритм следующей отчётной даты (обрабатывает смену режима/времени/пояса и простои).

      candidate = last_report_date + 1, а если чек-листов ещё не было — program_start_date;
      candidate = max(candidate, сегодня - 2);
      цикл по текущим mode/time/tz профиля:
        now < slot            → wait (рано, вернуть слот);
        now >= deadline       → дата пропущена, candidate += 1;
        slot и now входят в текущую непрерывную цепочку доступа → issue (возможна поздняя выдача);
        иначе                 → дни без доступа исключаются, candidate += 1.
    access_at проверяет принадлежность момента текущей цепочке, включая смежные продления.
    """
    if last_report_date is not None:
        candidate = last_report_date + timedelta(days=1)
    elif program_start_date is not None:
        candidate = program_start_date
    else:
        return None
    candidate = max(candidate, local_today(now, tz) - timedelta(days=2))
    for _ in range(MAX_PLAN_STEPS):
        slot = slot_for(candidate, mode, checklist_time, tz)
        deadline = deadline_for(candidate, mode, tz)
        if now < slot:
            return Plan("wait", candidate, slot, deadline)
        if now < deadline and access_at(slot) and access_at(now):
            return Plan("issue", candidate, slot, deadline)
        candidate += timedelta(days=1)
    return None  # недостижимо: за MAX_PLAN_STEPS суток слот всегда оказывается в будущем
