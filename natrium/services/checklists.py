"""Чек-листы: следующая отчётная дата, выдача со строками, отметки, перенос, закрытие по дедлайну.

Сервис не вызывает Telegram и не коммитит (коммит — на вызывающем: хендлер или планировщик).
Блокировки: профиль FOR UPDATE при выдаче; при отметке и закрытии порядок строго «награды → чек-лист → строка».
Завершение чек-листа (очки, серия, итог дня) — только `complete_checklist`.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Literal

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot.telegram_io import RATE_LIMITED
from natrium.models import (
    AccessPeriod,
    Assignment,
    Checklist,
    ChecklistLine,
    Direction,
    DirectionWeek,
    PointsLedger,
    ProgramWeek,
    TelegramUser,
    UserProfile,
)
from natrium.services.assignments import render_line_text, week_target, weekdays_phrase
from natrium.services.events import record_event
from natrium.services.progression_outbox import enqueue_message, morning_not_before
from natrium.services.challenges import ChallengeInfo, challenges_for_week
from natrium.services.rewards import award, get_rewards, notify_excused, perfect_day_reached, settle_streak
from natrium.services.rewards_rules import POINTS
from natrium.services.schedule import Plan, local_today, night_ending_on, plan_next
from natrium.services.service_state import outage_between, outage_excuses
from natrium.services.workouts import (
    WORKOUT_LABELS, WorkoutProgress, direction_weeks, typed_workouts, workout_counts, workout_terms,
)

ACTIONS = {"d": "done", "n": "not_today", "p": "postponed", "f": "failed", "e": "done"}
ALLOWED_ACTIONS = {"daily": "dn", "weekly_planned": "dpf", "weekly_offplan": "e"}


# --- снимок для отрисовки ----------------------------------------------------------------------

@dataclass(frozen=True)
class LineSnapshot:
    line_id: int
    direction_code: str
    emoji: str
    direction_title: str
    text: str
    kind: str
    required: bool
    answer: str | None
    week_done: int
    week_target: int
    points: int = 0  # очки за отметку «сделано» (points_ledger этой строки)
    typed_workout: bool = False
    workout_type: str | None = None
    workout_progress: str | None = None
    assignment_id: int | None = None
    diary_prompt: str | None = None


@dataclass(frozen=True)
class ChecklistSnapshot:
    checklist_id: int
    report_date: date
    mode: str
    program_week: int
    closed: bool  # закрыт или дедлайн уже наступил: кнопок нет
    lines: list[LineSnapshot] = field(default_factory=list)
    challenges: list[ChallengeInfo] = field(default_factory=list)  # только направления, где челлендж есть
    excused: bool = False  # день не учитывается из-за сбоя
    week_day: int = 0  # день личной недели (1–7)


async def week_done_counts(session: AsyncSession, user_id: int, program_week: int) -> dict[int, int]:
    """Зачтённые отметки каждого назначения в программной неделе."""
    counts = await workout_counts(session, user_id, program_week)
    if not counts:
        return {}
    assignments = (await session.scalars(
        select(Assignment).where(Assignment.id.in_(counts)).execution_options(populate_existing=True)
    )).all()
    terms = await direction_weeks(session, user_id, program_week)
    result = {}
    for a in assignments:
        target, full = workout_terms(a, terms.get(a.id))
        result[a.id] = counts[a.id].credited(full=full, per_week=target)
    return result


async def load_snapshot(session: AsyncSession, checklist_id: int, *, now: datetime) -> ChecklistSnapshot | None:
    cl = await session.scalar(
        select(Checklist).where(Checklist.id == checklist_id).execution_options(populate_existing=True)
    )
    if cl is None:
        return None
    rows = (
        await session.execute(
            select(ChecklistLine, Direction.emoji, Direction.title, Assignment)
            .join(Direction, Direction.code == ChecklistLine.direction_code)
            .join(Assignment, Assignment.id == ChecklistLine.assignment_id)
            .where(ChecklistLine.checklist_id == checklist_id)
            .order_by(ChecklistLine.position)
            .execution_options(populate_existing=True)
        )
    ).all()
    counts = await workout_counts(session, cl.user_id, cl.program_week)
    terms = await direction_weeks(session, cl.user_id, cl.program_week)
    per_week = {row.direction_code: row.per_week for row in terms.values()}
    points = {
        line_id: int(total) for line_id, total in (await session.execute(
            select(PointsLedger.line_id, func.sum(PointsLedger.points))
            .where(PointsLedger.line_id.in_([line.id for line, *_ in rows]),
                   PointsLedger.reason.in_(("daily_done", "weekly_done")))
            .group_by(PointsLedger.line_id)
        )).all()
    }
    lines = []
    for line, emoji, title, a in rows:
        typed = typed_workouts(a)
        target, full = workout_terms(a, terms.get(a.id))
        progress = counts.get(a.id, WorkoutProgress())
        lines.append(LineSnapshot(
            line_id=line.id, direction_code=line.direction_code, emoji=emoji, direction_title=title,
            text=line.text, kind=line.kind, required=line.required, answer=line.answer,
            week_done=progress.credited(full=full, per_week=target),
            week_target=target if typed else per_week.get(line.direction_code, target),
            points=points.get(line.id, 0),
            typed_workout=typed, workout_type=line.workout_type,
            workout_progress=progress.describe(target, full=full) if typed else None,
            assignment_id=line.assignment_id,
            diary_prompt=(a.level_snapshot.get("rules") or {}).get("diary_prompt"),
        ))
    return ChecklistSnapshot(
        checklist_id=cl.id, report_date=cl.report_date, mode=cl.mode, program_week=cl.program_week,
        closed=cl.closed_at is not None or now >= cl.deadline_at, lines=lines, excused=cl.excused_reason is not None,
        week_day=cl.week_day,
        challenges=[c for c in await challenges_for_week(session, cl.user_id, cl.program_week) if c.text],
    )


# --- следующая отчётная дата и выдача ----------------------------------------------------------

def is_onboarded(profile: UserProfile | None) -> bool:
    return bool(
        profile and profile.onboarding_completed_at and profile.checklist_mode and profile.checklist_time
        and profile.program_start_date
    )


async def continuous_access_start(session: AsyncSession, user_id: int, now: datetime) -> datetime | None:
    """Начало непрерывной цепочки доступа, содержащей now."""
    periods = (
        await session.execute(
            select(AccessPeriod.starts_at, AccessPeriod.ends_at)
            .where(AccessPeriod.user_id == user_id, AccessPeriod.starts_at <= now)
            .order_by(AccessPeriod.starts_at)
        )
    ).all()
    start = end = None  # end = None у найденной цепочки — бессрочный доступ
    for period_start, period_end in periods:
        if start is None or (end is not None and period_start > end):
            start, end = period_start, period_end
        elif end is not None:
            end = None if period_end is None else max(end, period_end)
    return start if start is not None and (end is None or now < end) else None


async def _plan(session: AsyncSession, profile: UserProfile, now: datetime) -> Plan | None:
    last = await session.scalar(select(func.max(Checklist.report_date)).where(Checklist.user_id == profile.user_id))
    access_start = await continuous_access_start(session, profile.user_id, now)

    assert profile.checklist_mode and profile.checklist_time
    return plan_next(
        now=now, last_report_date=last, program_start_date=profile.program_start_date,
        mode=profile.checklist_mode, checklist_time=profile.checklist_time, tz=profile.timezone,
        access_at=lambda moment: access_start is not None and access_start <= moment <= now,
    )


async def next_checklist_plan(session: AsyncSession, user_id: int, *, now: datetime) -> Plan | None:
    """Следующий чек-лист по ТЕКУЩИМ настройкам профиля.

    Plan.action == "issue" — выдать сейчас; "wait" — рано, Plan.slot — когда придёт и Plan.report_date — за какую дату.
    None — онбординг не завершён.
    """
    profile = await session.get(UserProfile, user_id, populate_existing=True)
    if not is_onboarded(profile):
        return None
    assert profile is not None
    return await _plan(session, profile, now)


async def postponed_assignment_ids(session: AsyncSession, user_id: int, report_date: date) -> set[int]:
    """Назначения, чья недельная строка перенесена на эту отчётную дату."""
    return set(
        (
            await session.scalars(
                select(ChecklistLine.assignment_id)
                .join(Checklist, Checklist.id == ChecklistLine.checklist_id)
                .where(Checklist.user_id == user_id, ChecklistLine.answer == "postponed",
                       ChecklistLine.postponed_to == report_date)
            )
        ).all()
    )


def compose_line(
    a: Assignment, *, report_date: date, mode: str, done: int, postponed_here: set[int],
    terms: DirectionWeek | None = None,
) -> dict | None:
    """Строка одного назначения на дату (без position) или None, если строки нет (цель недели выполнена)."""
    snap = a.level_snapshot
    # Обычные строки отражают действующие настройки назначения при выдаче и синхронизации.
    # Типизированные строки должны использовать те же условия недели, что и зачёт.
    effective_terms = terms if typed_workouts(a) else None
    text = render_line_text(
        snap, a.params, plan_b=effective_terms.plan_b if effective_terms is not None else a.plan_b,
        per_week=effective_terms.per_week if effective_terms is not None else week_target(a),
    )
    night = night_ending_on(report_date, mode) if snap["report_scope"] == "night" else None
    if snap["cadence"] == "daily":
        kind, required = "daily", True
    else:
        if done >= (effective_terms.per_week if effective_terms is not None else week_target(a)):
            return None  # цель недели выполнена: строки нет до следующей программной недели
        planned = a.planned_weekdays or []
        if report_date.weekday() in planned or a.id in postponed_here:
            kind, required = "weekly_planned", True
        else:
            kind, required = "weekly_offplan", False
            if planned:
                text = f"{text} — по плану {weekdays_phrase(planned)}"
    return {
        "assignment_id": a.id, "direction_code": a.direction_code, "kind": kind, "required": required,
        "text": text, "night_ending_on": night,
    }


async def _compose_lines(
    session: AsyncSession, user_id: int, *, report_date: date, program_week: int, mode: str
) -> list[dict]:
    """Состав строк на дату (спецификация, раздел 3)."""
    assignments = list(
        (
            await session.scalars(
                select(Assignment)
                .join(Direction, Direction.code == Assignment.direction_code)
                .where(Assignment.user_id == user_id, Assignment.status == "active",
                       Assignment.starts_program_week <= program_week)
                .order_by(Direction.position)
            )
        ).all()
    )
    done = await week_done_counts(session, user_id, program_week)
    terms = await direction_weeks(session, user_id, program_week)
    postponed_here = await postponed_assignment_ids(session, user_id, report_date)
    result = [
        row for a in assignments
        if (row := compose_line(a, report_date=report_date, mode=mode, done=done.get(a.id, 0),
                                postponed_here=postponed_here, terms=terms.get(a.id))) is not None
    ]
    for position, row in enumerate(result, 1):
        row["position"] = position
    return result


async def weeks_pending(session: AsyncSession, user_id: int) -> bool:
    """Есть неделя, чей последний день закрыт, а закрытия недели ещё не было (её закроет шаг `_weeks`)."""
    return bool(await session.scalar(select(exists().where(
        Checklist.user_id == user_id, Checklist.week_day == 7, Checklist.closed_at.is_not(None),
        ~exists().where(ProgramWeek.user_id == user_id, ProgramWeek.program_week == Checklist.program_week)))))


async def issue_checklist(
    session: AsyncSession, user_id: int, *, now: datetime, early: bool = False,
) -> Checklist | None:
    """Выдаёт следующий чек-лист, если подошёл срок. Идемпотентно (UNIQUE user+report_date + блокировка профиля).

    early — досрочная выдача (services/early_checklist): слот ещё впереди, но отчётный день уже наступил.
    Чек-лист ставится на доставку сейчас, дедлайн обычный. Доступ и открытые чек-листы проверяет вызывающий.
    """
    profile = await session.scalar(
        select(UserProfile).where(UserProfile.user_id == user_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if not is_onboarded(profile):
        return None
    assert profile is not None
    plan = await _plan(session, profile, now)
    if plan is None or plan.action != ("wait" if early else "issue"):
        return None
    if early and plan.report_date > local_today(now, profile.timezone):
        return None
    telegram_id = await session.scalar(select(TelegramUser.telegram_id).where(TelegramUser.id == user_id))
    assert telegram_id is not None
    last_index = await session.scalar(
        select(func.max(Checklist.program_day_index)).where(Checklist.user_id == user_id)
    )
    index = (last_index or 0) + 1
    week = (index - 1) // 7 + 1
    # Переходы недели (новый уровень, поддержание, возврат, изменённая частота) применяются до состава строк.
    from natrium.services.progression import prepare_week  # поздний импорт: progression использует этот модуль

    await prepare_week(session, user_id, week, now)
    lines = await _compose_lines(
        session, user_id, report_date=plan.report_date, program_week=week, mode=profile.checklist_mode or ""
    )
    challenges = await challenges_for_week(session, user_id, week)
    has_required = any(row["required"] for row in lines)
    first_day = (index - 1) % 7 == 0
    send_challenge = first_day and any(c.text and not c.completed for c in challenges)
    stmt = (
        insert(Checklist)
        .values(
            user_id=user_id, report_date=plan.report_date, mode=profile.checklist_mode, timezone=profile.timezone,
            scheduled_for=now if early else plan.slot, deadline_at=plan.deadline, program_day_index=index, program_week=week,
            week_day=(index - 1) % 7 + 1,
            # Чек-лист без строк отправляем ради челленджей только в первый день недели.
            delivery_state="pending" if lines or send_challenge else "sent",
            chat_id=telegram_id,
            created_at=now,
            completed_at=None if has_required else now,
        )
        .on_conflict_do_nothing(index_elements=[Checklist.user_id, Checklist.report_date])
        .returning(Checklist.id)
    )
    checklist_id = (await session.execute(stmt)).scalar_one_or_none()
    if checklist_id is None:
        return None
    for row in lines:
        session.add(ChecklistLine(checklist_id=checklist_id, **row))
    await session.flush()
    return await session.get(Checklist, checklist_id, populate_existing=True)


# --- завершение и лишние строки ----------------------------------------------------------------

@dataclass(frozen=True)
class Completion:
    points: int  # начислено за заполнение и идеальный день
    perfect: bool


async def queue_day_summary(session: AsyncSession, cl: Checklist, *, now: datetime, not_before: datetime) -> None:
    """Итог дня через очередь. Тело строится сейчас: вызывать после начислений и учёта серии."""
    from natrium.services import rewards_messages  # noqa: F401  регистрирует секции наград в итоге дня
    from natrium.services.day_summary import build_day_summary  # поздний импорт: day_summary использует этот модуль

    body = await build_day_summary(session, cl.id, now=now)
    assert body is not None
    await enqueue_message(session, user_id=cl.user_id, kind="day_summary", ref_key=f"day_summary:{cl.id}",
                          body=body, not_before=not_before)


async def complete_checklist(
    session: AsyncSession, cl: Checklist, *, now: datetime, immediate: bool = True, in_chat: bool = False,
) -> Completion | None:
    """Все обязательные строки отвечены: событие, очки, идеальный день, серия и итог дня. Только один раз.

    Вызывающий держит `user_rewards` и строку чек-листа. immediate — действие ученика: сообщения не ждут утра.
    in_chat — отметка в чате: итог дня захватывается (summary_state='sending') и отправляется после commit,
    иначе уходит через очередь. None — завершать нечего; чек-лист без обязательных строк получает только
    completed_at (так же считает `rebuild_rewards`).
    """
    if cl.completed_at is not None:
        return None
    await session.flush()
    required, open_required, done, answered = (await session.execute(
        select(
            func.count().filter(ChecklistLine.required.is_(True)),
            func.count().filter(ChecklistLine.required.is_(True), ChecklistLine.answer.is_(None)),
            func.count().filter(ChecklistLine.answer == "done"),
            func.count().filter(ChecklistLine.answer.is_not(None)),
        ).where(ChecklistLine.checklist_id == cl.id)
    )).one()
    if open_required:
        return None
    cl.completed_at = now
    if not required:
        await session.flush()
        return None
    if in_chat:
        cl.summary_state = "sending"
    await record_event(
        session, user_id=cl.user_id, kind="checklist_completed", event_key=f"checklist_completed:{cl.id}",
        occurred_at=now, report_date=cl.report_date, checklist_id=cl.id,
        payload={"done": done, "required": required, "answered": answered},
    )
    points = 0
    if await award(session, cl.user_id, reason="checklist_filled", key=f"pts:filled:{cl.id}", now=now,
                   immediate=immediate, report_date=cl.report_date, program_week=cl.program_week,
                   checklist_id=cl.id):
        points += POINTS["checklist_filled"]
    perfect = await _award_perfect_day(session, cl, now, immediate=immediate)
    if perfect:
        points += POINTS["perfect_day"]
    await settle_streak(session, cl.user_id, now, summary_checklist_id=cl.id, immediate=immediate)
    if not in_chat:
        tz = await session.scalar(select(UserProfile.timezone).where(UserProfile.user_id == cl.user_id))
        await queue_day_summary(session, cl, now=now,
                                not_before=now if immediate else morning_not_before(now, tz))
    await session.flush()
    return Completion(points, perfect)


async def _award_perfect_day(session: AsyncSession, cl: Checklist, now: datetime, *, immediate: bool) -> bool:
    if not await perfect_day_reached(session, cl.id):
        return False
    return await award(session, cl.user_id, reason="perfect_day", key=f"pts:perfect_day:{cl.id}", now=now,
                       immediate=immediate, report_date=cl.report_date, program_week=cl.program_week,
                       checklist_id=cl.id)


async def renumber_lines(session: AsyncSession, checklist_id: int) -> None:
    rows = (await session.execute(
        select(ChecklistLine, Direction.position)
        .join(Direction, Direction.code == ChecklistLine.direction_code)
        .where(ChecklistLine.checklist_id == checklist_id).order_by(Direction.position)
    )).all()
    for n, (line, _) in enumerate(rows, 1):
        if line.position != n:
            line.position = n


async def drop_empty_pending(session: AsyncSession, cl: Checklist) -> None:
    """Неотправленный чек-лист, оставшийся без строк, шлём только ради челленджей в первый день недели (как выдача)."""
    if cl.delivery_state not in ("pending", "uncertain"):
        return
    if await session.scalar(select(exists().where(ChecklistLine.checklist_id == cl.id))):
        return
    if cl.week_day == 1 and any(
            c.text and not c.completed for c in await challenges_for_week(session, cl.user_id, cl.program_week)):
        return
    cl.delivery_state, cl.next_attempt_at = "sent", None


async def week_goal_met(session: AsyncSession, user_id: int, program_week: int, assignment_id: int) -> bool:
    """Зачтённое уже равно цели недели (та же цель, что и у зачёта)."""
    a = await session.get(Assignment, assignment_id, populate_existing=True)
    assert a is not None
    target, _ = workout_terms(a, (await direction_weeks(session, user_id, program_week)).get(assignment_id))
    return (await week_done_counts(session, user_id, program_week)).get(assignment_id, 0) >= target


async def _drop_goal_lines(
    session: AsyncSession, user_id: int, program_week: int, assignment_id: int, now: datetime,
) -> list[Checklist]:
    """Цель недели выполнена: неотвеченные недельные строки убираются из открытых чек-листов этой недели.

    Возвращает изменённые чек-листы (по возрастанию даты); завершить их должен вызывающий.
    """
    checklists = (await session.scalars(
        select(Checklist)
        .where(Checklist.user_id == user_id, Checklist.program_week == program_week,
               Checklist.closed_at.is_(None), Checklist.deadline_at > now)
        .order_by(Checklist.report_date).with_for_update().execution_options(populate_existing=True)
    )).all()
    changed = []
    for cl in checklists:
        lines = (await session.scalars(
            select(ChecklistLine)
            .where(ChecklistLine.checklist_id == cl.id, ChecklistLine.assignment_id == assignment_id,
                   ChecklistLine.kind != "daily", ChecklistLine.answer.is_(None))
            .with_for_update().execution_options(populate_existing=True)
        )).all()
        if not lines:
            continue
        for line in lines:
            await session.delete(line)
        await session.flush()
        await renumber_lines(session, cl.id)
        await drop_empty_pending(session, cl)
        changed.append(cl)
    return changed


# --- отметка -----------------------------------------------------------------------------------

@dataclass
class MarkResult:
    status: Literal["ok", "already", "expired", "denied", "goal_met"]
    checklist_id: int | None = None
    summary_claimed: bool = False  # итог дня захвачен (summary_state='sending'): отправить после commit
    redraw_checklist_ids: list[int] = field(default_factory=list)
    points: int = 0  # очки, начисленные этой отметкой
    reaction: str | None = None  # набор похвалы: perfect_day | week_goal | done | not_today


async def mark_line(
    session: AsyncSession, *, user_id: int, line_id: int, action: str, now: datetime,
    workout_type: str | None = None, expected_assignment_id: int | None = None,
) -> MarkResult:
    """Ответ по строке (раздел 5). Ответ ставится один раз; повтор и поздний callback ничего не меняют.

    Недельная строка при уже выполненной цели не отвечается: она удаляется, статус `goal_met`.
    """
    if action not in ACTIONS or (workout_type is not None and workout_type not in WORKOUT_LABELS):
        return MarkResult("denied")
    found = (await session.execute(
        select(Checklist.id, Checklist.program_week, ChecklistLine.assignment_id, ChecklistLine.kind)
        .join(ChecklistLine, ChecklistLine.checklist_id == Checklist.id)
        .where(ChecklistLine.id == line_id, Checklist.user_id == user_id)
    )).first()
    if found is None:
        return MarkResult("denied")
    checklist_id = found.id
    await get_rewards(session, user_id)  # порядок блокировок: награды → чек-лист → строка
    cl = await session.scalar(
        select(Checklist).where(Checklist.id == checklist_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if cl is None or cl.user_id != user_id:
        return MarkResult("denied")
    line = await session.scalar(
        select(ChecklistLine).where(ChecklistLine.id == line_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if line is None and found.kind != "daily" and await week_goal_met(
            session, user_id, found.program_week, found.assignment_id):
        return MarkResult("goal_met", cl.id)  # строку убрала параллельная отметка, пока мы ждали блокировку
    if line is None or (expected_assignment_id is not None and expected_assignment_id != line.assignment_id):
        return MarkResult("denied", cl.id)
    if cl.closed_at is not None or now >= cl.deadline_at:
        return MarkResult("expired", cl.id)
    if line.answer is not None:
        return MarkResult("already", cl.id)

    # Перенос может сменить вид строки, пока открыт выбор типа.
    if workout_type is not None and action in ("d", "e") and line.kind in ("weekly_planned", "weekly_offplan"):
        action = "d" if line.kind == "weekly_planned" else "e"
    if action not in ALLOWED_ACTIONS[line.kind]:
        return MarkResult("denied", cl.id)
    if line.kind != "daily" and await week_goal_met(session, user_id, cl.program_week, line.assignment_id):
        trimmed = await _drop_goal_lines(session, user_id, cl.program_week, line.assignment_id, now)
        for other in trimmed:
            await complete_checklist(session, other, now=now)
        await session.flush()
        return MarkResult("goal_met", cl.id, redraw_checklist_ids=[
            c.id for c in trimmed if c.id != cl.id and c.message_id is not None])
    answer = ACTIONS[action]
    typed = False
    previous_done = None
    if answer == "done":
        assignment = await session.get(Assignment, line.assignment_id, populate_existing=True)
        typed = assignment is not None and typed_workouts(assignment)
        if typed != (workout_type is not None):
            return MarkResult("denied", cl.id)
        if typed:
            previous_done = (await week_done_counts(session, user_id, cl.program_week)).get(line.assignment_id, 0)
    elif workout_type is not None:
        return MarkResult("denied", cl.id)

    line.answer, line.answered_at, line.answered_by = answer, now, "user"
    line.workout_type = workout_type
    result = MarkResult("ok", cl.id)
    await record_event(
        session, user_id=user_id, kind="line_answered", event_key=f"line_answered:{line.id}", occurred_at=now,
        report_date=cl.report_date, assignment_id=line.assignment_id, checklist_id=cl.id, line_id=line.id,
        payload={"answer": answer, "kind": line.kind, "direction": line.direction_code,
                 "required": line.required, "report_date": cl.report_date.isoformat(),
                 "program_week": cl.program_week,
                 **({"workout_type": workout_type} if typed else {})},
    )
    if answer == "postponed":
        target = cl.report_date + timedelta(days=1)
        line.postponed_to = target
        await record_event(
            session, user_id=user_id, kind="weekly_postponed", event_key=f"weekly_postponed:{line.id}",
            occurred_at=now, report_date=cl.report_date, assignment_id=line.assignment_id, checklist_id=cl.id,
            line_id=line.id, payload={"postponed_to": target.isoformat()},
        )
        redraw = await _carry_postponed(session, cl, line, now)
        if redraw is not None:
            result.redraw_checklist_ids.append(redraw)
    await session.flush()
    if answer == "done":
        reason = "daily_done" if line.kind == "daily" else "weekly_done"
        if await award(session, user_id, reason=reason, key=f"pts:line:{line.id}", now=now, immediate=True,
                       report_date=cl.report_date, program_week=cl.program_week, checklist_id=cl.id,
                       line_id=line.id, assignment_id=line.assignment_id):
            result.points += POINTS[reason]

    trimmed: list[Checklist] = []
    if answer == "done" and line.kind != "daily" and await week_goal_met(
            session, user_id, cl.program_week, line.assignment_id):
        trimmed = await _drop_goal_lines(session, user_id, cl.program_week, line.assignment_id, now)
        result.redraw_checklist_ids.extend(c.id for c in trimmed if c.message_id is not None)
    completion = None
    # По порядку дат: каждый день учитывается в серии со своим итогом.
    for item in sorted({c.id: c for c in (cl, *trimmed)}.values(), key=lambda c: c.report_date):
        if item.id == cl.id:
            completion = await complete_checklist(session, cl, now=now, in_chat=True)
        else:
            await complete_checklist(session, item, now=now)
    if completion is None:  # отметка по необязательной строке уже заполненного чек-листа
        perfect = await _award_perfect_day(session, cl, now, immediate=True)
        result.points += POINTS["perfect_day"] if perfect else 0
    else:
        result.summary_claimed, perfect = True, completion.perfect
        result.points += completion.points
    result.redraw_checklist_ids = list(dict.fromkeys(result.redraw_checklist_ids))
    result.reaction = await _reaction(session, cl, line, answer, perfect, previous_done)
    await session.flush()
    return result


async def _reaction(
    session: AsyncSession, cl: Checklist, line: ChecklistLine, answer: str, perfect: bool, previous_done: int | None,
) -> str:
    """Набор похвалы: идеальный день → цель недели достигнута этой отметкой → «сделано» / «не сегодня»."""
    if perfect:
        return "perfect_day"
    if answer == "done":
        done = (await week_done_counts(session, cl.user_id, cl.program_week)).get(line.assignment_id, 0)
        terms = await direction_weeks(session, cl.user_id, cl.program_week)
        if previous_done is None:
            row = next((dw for dw in terms.values() if dw.direction_code == line.direction_code), None)
        else:
            row = terms.get(line.assignment_id)
        target = row.per_week if row is not None else None
        if target is None:
            assignment = await session.get(Assignment, line.assignment_id)
            target = week_target(assignment) if assignment is not None else None
        if target is not None and done == target and (previous_done is None or previous_done < done):
            return "week_goal"
        return "done"
    return "not_today"


async def _carry_postponed(session: AsyncSession, cl: Checklist, line: ChecklistLine, now: datetime) -> int | None:
    """Перенос уже выданному чек-листу R+1 (возможно только после смены режима). Возвращает его id для перерисовки."""
    nxt = await session.scalar(
        select(Checklist)
        .where(Checklist.user_id == cl.user_id, Checklist.report_date == cl.report_date + timedelta(days=1))
        .with_for_update().execution_options(populate_existing=True)
    )
    if nxt is None or nxt.closed_at is not None or now >= nxt.deadline_at:
        return None
    assignment = await session.get(Assignment, line.assignment_id)
    assert assignment is not None
    typed = typed_workouts(assignment)
    plan_b = assignment.plan_b
    per_week = week_target(assignment)
    if typed:
        terms = (await direction_weeks(session, cl.user_id, nxt.program_week)).get(assignment.id)
        if terms is None or assignment.status != "active":
            return None  # другая неделя уже началась с новым назначением
        done = (await week_done_counts(session, cl.user_id, nxt.program_week)).get(assignment.id, 0)
        if done >= terms.per_week:
            return None
        plan_b = terms.plan_b
        per_week = terms.per_week
    text = render_line_text(assignment.level_snapshot, assignment.params, plan_b=plan_b, per_week=per_week)
    required = nxt.completed_at is None
    existing = await session.scalar(
        select(ChecklistLine)
        .where(ChecklistLine.checklist_id == nxt.id, ChecklistLine.direction_code == line.direction_code)
        .with_for_update()
    )
    if existing is None:
        position = (await session.scalar(
            select(func.coalesce(func.max(ChecklistLine.position), 0)).where(ChecklistLine.checklist_id == nxt.id)
        )) + 1
        snap = assignment.level_snapshot
        session.add(ChecklistLine(
            checklist_id=nxt.id, assignment_id=assignment.id, direction_code=line.direction_code, position=position,
            kind="weekly_planned", required=required, text=text,
            night_ending_on=night_ending_on(nxt.report_date, nxt.mode) if snap["report_scope"] == "night" else None,
        ))
    elif existing.answer is None and (not typed or existing.assignment_id == assignment.id):
        existing.kind, existing.required, existing.text = "weekly_planned", required, text
    else:
        return None
    await session.flush()
    return nxt.id


# --- закрытие по дедлайну и повторное открытие -------------------------------------------------

@dataclass
class CloseResult:
    checklist_id: int
    chat_id: int
    message_id: int | None
    missed: int


UNREACHABLE = "unreachable:"  # пометка в last_error: ученик заблокировал бота
ACCESS_INTERRUPTED = "access interrupted"


async def _blocked(session: AsyncSession, cl: Checklist, delivered: bool) -> bool:
    if (cl.last_error or "").startswith(UNREACHABLE):
        return True
    if delivered:
        return False
    # До этого чек-листа могли и не пробовать слать: смотрим последний, про который известен ответ Telegram.
    previous = (await session.execute(
        select(Checklist.last_error).where(
            Checklist.user_id == cl.user_id, Checklist.program_day_index < cl.program_day_index,
            or_(Checklist.sent_at.is_not(None), Checklist.last_error.startswith(UNREACHABLE)),
        ).order_by(Checklist.program_day_index.desc()).limit(1)
    )).first()
    return previous is not None and (previous.last_error or "").startswith(UNREACHABLE)


async def _excused_reason(session: AsyncSession, cl: Checklist) -> str | None:
    """Почему закрываемый день не учитывается (None — обычный зачёт)."""
    if cl.completed_at is not None or not await session.scalar(select(exists().where(
            ChecklistLine.checklist_id == cl.id, ChecklistLine.required.is_(True)))):
        return None
    delivered = cl.sent_at is not None or cl.message_id is not None
    if await _blocked(session, cl, delivered):
        return None
    if not delivered and cl.last_error != ACCESS_INTERRUPTED:
        return "not_delivered"
    return "outage" if await outage_excuses(session, cl.scheduled_for, cl.deadline_at) else None


async def due_checklist_ids(session: AsyncSession, *, now: datetime) -> list[int]:
    stmt = select(Checklist.id).where(Checklist.closed_at.is_(None), Checklist.deadline_at <= now)
    return list((await session.scalars(stmt.order_by(Checklist.deadline_at, Checklist.id))).all())


async def close_checklist(session: AsyncSession, checklist_id: int, *, now: datetime) -> CloseResult | None:
    """Закрытие по дедлайну: неотвеченные обязательные строки → missed (системой). None — закрывать нечего.

    После закрытия учитывается день серии (заморозка или обрыв; `rewards.settle_streak`).
    """
    due = (await session.execute(
        select(Checklist.user_id, Checklist.closed_at, Checklist.deadline_at).where(Checklist.id == checklist_id)
    )).first()
    if due is None or due.closed_at is not None or now < due.deadline_at:
        return None
    await get_rewards(session, due.user_id)  # порядок блокировок: награды → чек-лист
    cl = await session.scalar(
        select(Checklist).where(Checklist.id == checklist_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if cl is None or cl.closed_at is not None or now < cl.deadline_at:
        return None
    missed_ids = list(
        (
            await session.scalars(
                update(ChecklistLine)
                .where(ChecklistLine.checklist_id == cl.id, ChecklistLine.required.is_(True),
                       ChecklistLine.answer.is_(None))
                .values(answer="missed", answered_at=cl.deadline_at, answered_by="system")
                .returning(ChecklistLine.id)
            )
        ).all()
    )
    cl.closed_at = now
    cl.excused_reason = await _excused_reason(session, cl)
    if cl.reminder_state is None:
        cl.reminder_state = "skipped"
    if cl.delivery_state in ("pending", "uncertain"):
        cl.delivery_state = "failed"
        cl.last_error = cl.last_error or "deadline_passed"
    await record_event(
        session, user_id=cl.user_id, kind="checklist_closed", event_key=f"checklist_closed:{cl.id}", occurred_at=now,
        report_date=cl.report_date, checklist_id=cl.id,
        payload={"missed": len(missed_ids), "completed": cl.completed_at is not None},
    )
    await settle_streak(session, cl.user_id, now)
    if cl.excused_reason is not None:
        await notify_excused(session, cl.user_id, cl.report_date, now)
    await session.flush()
    return CloseResult(cl.id, cl.chat_id, cl.message_id, len(missed_ids))


async def open_checklists(session: AsyncSession, user_id: int, *, now: datetime) -> list[Checklist]:
    """Выданные незакрытые чек-листы со строками и дедлайном в будущем — по возрастанию даты.

    Ещё не отправленный (pending) виден, только если доставку задержал сбой или прерывался доступ.
    """
    access_start = await continuous_access_start(session, user_id, now)
    manual_pending = Checklist.delivery_state == "pending"
    if access_start is not None:
        manual_pending = manual_pending & or_(
            Checklist.scheduled_for < access_start, Checklist.last_error != RATE_LIMITED,
            and_(Checklist.scheduled_for < now, outage_between(Checklist.scheduled_for, now)),
        )
    stmt = (
        select(Checklist)
        .where(
            Checklist.user_id == user_id, Checklist.closed_at.is_(None), Checklist.deadline_at > now,
            Checklist.delivery_state.in_(("sent", "uncertain", "failed"))
            | manual_pending,
            exists().where(ChecklistLine.checklist_id == Checklist.id),
        )
        .order_by(Checklist.report_date)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


async def mark_reopened(session: AsyncSession, checklist_id: int, *, message_id: int, now: datetime) -> None:
    """Чек-лист отправлен заново: новый message_id, доставка считается состоявшейся."""
    await session.execute(
        update(Checklist).where(Checklist.id == checklist_id)
        .values(message_id=message_id, delivery_state="sent", sent_at=func.coalesce(Checklist.sent_at, now),
                last_error=None)  # ученик сам открыл чек-лист: бот у него не заблокирован
    )
