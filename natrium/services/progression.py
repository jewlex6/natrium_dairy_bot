"""Прогрессия (этап 03): закрытие личных недель, переходы уровней, предложения, привычки, мини-челленджи.

Сервис не вызывает Telegram и не коммитит. Любая мутация начинается с блокировки профиля
(`SELECT … FROM user_profiles FOR UPDATE`, тот же замок, что у issue_checklist), затем назначения → чек-листы →
строки. Идемпотентность: program_weeks / direction_weeks / progress_offers / habit_checks / bot_outbox пишутся через
INSERT … ON CONFLICT, события — через record_event (уникальный event_key).

Неделя закрыта окончательно, когда есть её чек-лист с week_day = 7 и все её чек-листы closed. Недели закрываются
по порядку. Решение пользователя действует с «недели вступления» E (effective_week): если в последней выданной
неделе M ещё нет закрытых чек-листов, E = M (применяется сразу, строки перепривязываются), иначе E = M + 1
(решение ждёт первого чек-листа этой недели: prepare_week вызывается из issue_checklist).
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from aiogram.types import InlineKeyboardMarkup
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from natrium.models import (
    Assignment,
    Checklist,
    ChecklistLine,
    Direction,
    DirectionWeek,
    HabitCheck,
    Level,
    ProgramWeek,
    ProgressOffer,
    UserEvent,
    UserProfile,
)
from natrium.services.assignments import (
    AssignmentError,
    announce_unlocked,
    create_next_assignment,
    level_track,
    week_target,
)
from natrium.services.catalog import RETIRED_LEVEL_KEYS
from natrium.services.challenges import (
    ChallengeInfo as ChallengeInfo,
    ChallengeResult as ChallengeResult,
    challenges_for_week as challenges_for_week,
    complete_challenge as complete_challenge,
    current_challenges as current_challenges,
)
from natrium.services.checklists import compose_line, postponed_assignment_ids, week_done_counts
from natrium.services.events import record_event
from natrium.services.level_sync import allowed_frequencies, refresh_terms
from natrium.services.progression_messages import (
    render_checkpoint,
    render_habit_checks,
    render_offer,
    render_tips,
    render_week_summary,
    settle_offer_text,
    offer_keyboard,
)
from natrium.services import rewards_messages  # noqa: F401  регистрирует секции наград в итогах дня и недели
from natrium.services.progression_outbox import enqueue_message, morning_not_before
from natrium.services.progression_rules import (
    counted_days,
    PrevWeek,
    WeekInput,
    WeekResult,
    evaluate_week,
    stage_of,
)
from natrium.services.rewards import apply_week_rewards, choose_praise, get_rewards
from natrium.services.rewards_rules import EFFECT_PARTY
from natrium.services.stage_image import build_stage_payload
from natrium.services.survey import first_question
from natrium.services.texts import text
from natrium.services.trainers import notify_stage_completed
from natrium.services.week_summary import build_week_summary_data, week_totals
from natrium.services.workouts import direction_weeks
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)

HABIT_CODES = {"y": "yes", "s": "sometimes", "n": "no", "yes": "yes", "sometimes": "sometimes", "no": "no"}
LIVE_STATUSES = ("active", "scheduled", "deferred")


# --- замки и неделя вступления --------------------------------------------------------------------

async def lock_profile(session: AsyncSession, user_id: int) -> UserProfile | None:
    return await session.scalar(
        select(UserProfile).where(UserProfile.user_id == user_id).with_for_update()
        .execution_options(populate_existing=True)
    )


@dataclass(frozen=True)
class EffectiveWeek:
    week: int  # E — неделя, с которой начинают действовать изменения
    latest: int  # M — последняя выданная неделя (0, если чек-листов нет)
    started: bool  # E уже начата (в ней есть выданные чек-листы, и ни один не закрыт): изменение применяется сразу


async def latest_week(session: AsyncSession, user_id: int) -> int:
    return int(await session.scalar(select(func.max(Checklist.program_week)).where(Checklist.user_id == user_id)) or 0)


async def effective_week(session: AsyncSession, user_id: int, now: datetime | None = None) -> EffectiveWeek:
    """Неделя вступления решения. С now день считается окончательным и до тика планировщика: deadline_at <= now."""
    m = await latest_week(session, user_id)
    if m == 0:
        return EffectiveWeek(1, 0, False)
    final = Checklist.closed_at.is_not(None)
    if now is not None:
        final = or_(final, Checklist.deadline_at <= now)
    any_closed = await session.scalar(
        select(exists().where(Checklist.user_id == user_id, Checklist.program_week == m, final))
    )
    return EffectiveWeek(m + 1, m, False) if any_closed else EffectiveWeek(m, m, True)


# --- мелкие помощники ---------------------------------------------------------------------------------

async def _directions(session: AsyncSession) -> dict[str, Direction]:
    # Направления блокируем до назначений, в одном порядке для всех учеников.
    # FOR SHARE совместим с другими выдачами, но сериализует выбор с удалением в админке.
    directions = (await session.scalars(
        select(Direction).order_by(Direction.code).with_for_update(read=True)
    )).all()
    return {d.code: d for d in sorted(directions, key=lambda d: d.position)}


async def _expire_offers(session: AsyncSession, assignment_id: int) -> None:
    """Назначение ушло из active: его открытые предложения неактуальны (кроме «привычка не держится»)."""
    await session.execute(
        update(ProgressOffer)
        .where(ProgressOffer.assignment_id == assignment_id, ProgressOffer.status == "open",
               ProgressOffer.kind != "habit_slipping")
        .values(status="expired")
    )


async def _close(session: AsyncSession, a: Assignment, *, reason: str, week: int, now: datetime) -> None:
    a.status, a.close_reason, a.ended_week, a.closed_at = "closed", reason, week, now
    a.closes_at_week = a.pending_close_reason = None
    await session.flush()
    await _expire_offers(session, a.id)
    await record_event(
        session, user_id=a.user_id, kind="assignment_closed", event_key=f"assignment_closed:{a.id}",
        occurred_at=now, assignment_id=a.id,
        payload={"reason": reason, "week": week, "direction": a.direction_code,
                 "level_key": a.level_snapshot["key"]},
    )


async def _defer(session: AsyncSession, a: Assignment) -> None:
    a.status, a.resume_week = "deferred", None
    await session.flush()
    await _expire_offers(session, a.id)


def _apply_terms(a: Assignment, terms: dict[str, Any]) -> None:
    # Пользовательские дни остаются планом; до новой недельной цели остальные дни доступны для отметок.
    if "personal_per_week" in terms:
        a.personal_per_week = terms["personal_per_week"]
    if "target_per_week" in terms:
        a.target_per_week = terms["target_per_week"]
    if "plan_b" in terms:
        a.plan_b = bool(terms["plan_b"])


async def _level_position(session: AsyncSession, a: Assignment) -> int:
    return int(await session.scalar(select(Level.position).where(Level.id == a.level_id)) or 0)


async def _upsert_direction_week(session: AsyncSession, a: Assignment, week: int, now: datetime, *, overwrite: bool) -> None:
    """Условия направления на неделе. При выдаче — DO NOTHING; при применении внутри начатой недели — DO UPDATE."""
    snap = a.level_snapshot
    values = {
        "user_id": a.user_id, "program_week": week, "direction_code": a.direction_code, "assignment_id": a.id,
        "level_key": snap["key"], "level_position": await _level_position(session, a), "per_week": week_target(a),
        "target": a.target_per_week or snap["target_per_week"], "plan_b": a.plan_b, "accelerated": a.accelerated,
        "is_return": a.return_of_assignment_id is not None, "opened_at": now,
    }
    stmt = insert(DirectionWeek).values(**values)
    keys = ["user_id", "program_week", "direction_code"]
    if overwrite:
        update_cols = {k: stmt.excluded[k] for k in values if k not in keys and k != "opened_at"}
        stmt = stmt.on_conflict_do_update(
            index_elements=[getattr(DirectionWeek, k) for k in keys], set_=update_cols,
            where=DirectionWeek.closed_at.is_(None),
        )
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=[getattr(DirectionWeek, k) for k in keys])
    await session.execute(stmt)


# --- строки чек-листа при применении решения внутри начатой недели -----------------------------------------

async def _renumber(session: AsyncSession, checklist_id: int) -> None:
    rows = (await session.execute(
        select(ChecklistLine, Direction.position)
        .join(Direction, Direction.code == ChecklistLine.direction_code)
        .where(ChecklistLine.checklist_id == checklist_id).order_by(Direction.position)
    )).all()
    for n, (line, _) in enumerate(rows, 1):
        if line.position != n:
            line.position = n


async def sync_direction_lines(
    session: AsyncSession, user_id: int, week: int, direction: str, now: datetime
) -> list[int]:
    """Перепривязка строк направления в выданных чек-листах недели к действующему назначению (rebind).

    Отвеченные строки сохраняют ответ и текст, но засчитываются новому назначению; неотвеченные пересобираются
    по правилам состава строк (вид, обязательность, текст Плана Б), недельные могут исчезнуть. Недостающая строка
    добавляется в чек-лист, где уже есть другие строки. Возвращает id чек-листов с доставленным сообщением
    для перерисовки.
    """
    a = await session.scalar(
        select(Assignment).where(Assignment.user_id == user_id, Assignment.direction_code == direction,
                                 Assignment.status == "active").with_for_update()
    )
    if a is None:
        return []
    checklists = list((await session.scalars(
        select(Checklist)
        .where(Checklist.user_id == user_id, Checklist.program_week == week, Checklist.closed_at.is_(None),
                Checklist.deadline_at > now)
        .order_by(Checklist.report_date).with_for_update().execution_options(populate_existing=True)
    )).all())
    if not checklists:
        return []
    ids = [c.id for c in checklists]
    await session.execute(
        update(ChecklistLine)
        .where(ChecklistLine.checklist_id.in_(ids), ChecklistLine.direction_code == direction,
               ChecklistLine.answer.is_not(None), ChecklistLine.assignment_id != a.id)
        .values(assignment_id=a.id)
    )
    redraw: list[int] = []
    terms = (await direction_weeks(session, user_id, week)).get(a.id)
    done = (await week_done_counts(session, user_id, week)).get(a.id, 0)
    for cl in checklists:
        postponed = await postponed_assignment_ids(session, user_id, cl.report_date)
        row = compose_line(a, report_date=cl.report_date, mode=cl.mode, done=done, postponed_here=postponed, terms=terms)
        line = await session.scalar(
            select(ChecklistLine)
            .where(ChecklistLine.checklist_id == cl.id, ChecklistLine.direction_code == direction)
            .with_for_update().execution_options(populate_existing=True)
        )
        changed = False
        if line is not None and line.answer is None:
            if row is None:
                await session.delete(line)
            else:
                line.assignment_id, line.kind, line.required = a.id, row["kind"], row["required"]
                line.text, line.night_ending_on = row["text"], row["night_ending_on"]
            changed = True
        elif line is None and row is not None and cl.deadline_at > now:
            has_lines = await session.scalar(select(exists().where(ChecklistLine.checklist_id == cl.id)))
            if has_lines or (direction == "nutrition" and cl.message_id is not None):
                # заполненный чек-лист не должен «открываться» снова: добавленная строка необязательная
                row = {**row, "required": row["required"] and cl.completed_at is None}
                session.add(ChecklistLine(checklist_id=cl.id, position=99, **row))
                changed = True
        elif line is not None and line.assignment_id != a.id:
            line.assignment_id = a.id
        if changed:
            await session.flush()
            await _renumber(session, cl.id)
            unanswered_required = await session.scalar(
                select(func.count()).select_from(ChecklistLine).where(
                    ChecklistLine.checklist_id == cl.id, ChecklistLine.required.is_(True),
                    ChecklistLine.answer.is_(None))
            )
            if unanswered_required == 0 and cl.completed_at is None and cl.delivery_state != "pending":
                cl.completed_at = now
            if cl.message_id is not None:
                redraw.append(cl.id)
    await session.flush()
    return redraw


# --- переходы недели ------------------------------------------------------------------------------------------

def replacement_tracks(snapshot: dict) -> set[str]:
    rules = snapshot.get("rules") or {}
    return {level_track(snapshot), *(rules.get("replaces_tracks") or [])}


async def _supersede_habits(session: AsyncSession, new: Assignment) -> None:
    """Закреплённые привычки той же темы (новая версия задания) перестают проверяться."""
    tracks = replacement_tracks(new.level_snapshot)
    habits = (await session.scalars(
        select(Assignment).where(
            Assignment.user_id == new.user_id, Assignment.direction_code == new.direction_code,
            Assignment.status == "closed", Assignment.close_reason == "consolidated",
        ).with_for_update()
    )).all()
    for h in habits:
        if level_track(h.level_snapshot) in tracks:
            h.close_reason = "superseded"
    await session.flush()


async def _transition(
    session: AsyncSession, user_id: int, week: int, now: datetime, *, live: bool,
    extra_directions: Iterable[str] = (),
) -> list[int]:
    """Применяет к неделе всё, что назначено на неё и раньше (§6). live — неделя уже начата: строки перепривязываются."""
    assignments = list((await session.scalars(
        select(Assignment)
        .where(Assignment.user_id == user_id, Assignment.status.in_(LIVE_STATUSES))
        .order_by(Assignment.id).with_for_update().execution_options(populate_existing=True)
    )).all())
    touched: set[str] = set(extra_directions)
    # 1. отложенное закрытие (поддержание, копия-возврат)
    for a in assignments:
        if a.status == "active" and a.closes_at_week is not None and a.closes_at_week <= week:
            await _close(session, a, reason=a.pending_close_reason or "consolidated", week=week, now=now)
            touched.add(a.direction_code)
    # 2. восстановление отложенных заданий
    for a in assignments:
        if a.status == "deferred" and a.resume_week is not None and a.resume_week <= week:
            a.status, a.resume_week = "active", None
            touched.add(a.direction_code)
    await session.flush()
    # 3. назначения со следующей недели
    for s in [a for a in assignments if a.status == "scheduled" and a.starts_program_week <= week]:
        current = next((x for x in assignments if x.direction_code == s.direction_code and x.status == "active"), None)
        if current is not None:
            if s.return_of_assignment_id is not None:
                await _defer(session, current)
            else:
                same = level_track(current.level_snapshot) in replacement_tracks(s.level_snapshot)
                await _close(session, current, reason="replaced" if same else "consolidated", week=week, now=now)
        s.status, s.activated_at, s.accelerated = "active", now, s.already_doing
        await session.flush()
        payload = {"direction": s.direction_code, "level_key": s.level_snapshot["key"]}
        await record_event(
            session, user_id=user_id, kind="assignment_activated", event_key=f"assignment_activated:{s.id}",
            occurred_at=now, assignment_id=s.id, payload=payload,
        )
        if s.already_doing:
            await record_event(
                session, user_id=user_id, kind="already_doing", event_key=f"already_doing:{s.id}",
                occurred_at=now, assignment_id=s.id, payload=payload,
            )
        if s.return_of_assignment_id is None:
            await _supersede_habits(session, s)
        await announce_unlocked(session, s, now)
        touched.add(s.direction_code)
    # 4. отложенные условия (частота, План Б)
    for a in assignments:
        terms = a.pending_terms
        if a.status == "active" and terms and terms.get("from_week", 0) <= week:
            _apply_terms(a, terms)
            a.pending_terms = None
            touched.add(a.direction_code)
    await session.flush()
    # условия из каталога — только тем, чья эта неделя ещё не зафиксирована. Level читаем без блокировки:
    # админка блокирует Level, затем Assignment, а назначения у нас уже заблокированы.
    fixed = set((await session.scalars(select(DirectionWeek.assignment_id).where(
        DirectionWeek.user_id == user_id, DirectionWeek.program_week == week,
    ))).all())
    for a in assignments:
        if a.status == "active" and a.starts_program_week <= week and a.id not in fixed:
            level = await session.get(Level, a.level_id, populate_existing=True)
            if level is not None and await refresh_terms(session, a, level):
                touched.add(a.direction_code)
    await session.flush()
    # 5. условия направлений на неделе
    for a in assignments:
        if a.status == "active" and a.starts_program_week <= week:
            await _upsert_direction_week(session, a, week, now, overwrite=live)
    redraw: list[int] = []
    if live:
        for code in sorted(touched):
            redraw.extend(await sync_direction_lines(session, user_id, week, code, now))
    return list(dict.fromkeys(redraw))


async def prepare_week(session: AsyncSession, user_id: int, week: int, now: datetime) -> None:
    """Вызывается при выдаче чек-листа недели `week` под блокировкой профиля; повторный вызов ничего не меняет."""
    await _transition(session, user_id, week, now, live=False)


async def apply_now(
    session: AsyncSession, user_id: int, now: datetime, *, directions: Iterable[str] = ()
) -> list[int]:
    """Применить ожидающее в уже начатой неделе (E == M). Возвращает id чек-листов для перерисовки."""
    eff = await effective_week(session, user_id, now)
    if not eff.started:
        return []
    return await _transition(session, user_id, eff.week, now, live=True, extra_directions=directions)


@dataclass
class ScheduleResult:
    starts_program_week: int
    applied_now: bool
    redraw_checklist_ids: list[int] = field(default_factory=list)


async def schedule_assignment(session: AsyncSession, a: Assignment, *, now: datetime) -> ScheduleResult:
    """Завершённая карточка нового уровня: setup → scheduled с недели E; в начатой неделе — сразу применяется."""
    await lock_profile(session, a.user_id)
    eff = await effective_week(session, a.user_id, now)
    a.status, a.starts_program_week = "scheduled", eff.week
    await session.flush()
    await record_event(
        session, user_id=a.user_id, kind="level_scheduled", event_key=f"level_scheduled:{a.id}", occurred_at=now,
        assignment_id=a.id,
        payload={"direction": a.direction_code, "level_key": a.level_snapshot["key"], "from_week": eff.week,
                 "immediate": eff.started},
    )
    redraw: list[int] = []
    if eff.started:
        redraw = await _transition(session, a.user_id, eff.week, now, live=True, extra_directions=[a.direction_code])
    return ScheduleResult(eff.week, eff.started, redraw)


async def pending_setup_assignments(session: AsyncSession, user_id: int) -> list[Assignment]:
    """Карточки нового уровня, ждущие настройки (повторное открытие, меню этапа 04)."""
    return list((await session.scalars(
        select(Assignment)
        .join(Direction, Direction.code == Assignment.direction_code)
        .join(UserProfile, UserProfile.user_id == Assignment.user_id)
        .where(Assignment.user_id == user_id, Assignment.status == "setup",
               UserProfile.onboarding_completed_at.is_not(None))
        .order_by(Direction.position)
    )).all())


# --- закрытие недели ---------------------------------------------------------------------------------------------

@dataclass
class CloseWeeksResult:
    weeks: list[int] = field(default_factory=list)
    redraw_checklist_ids: list[int] = field(default_factory=list)


@dataclass
class _Ctx:
    user_id: int
    week: int
    now: datetime
    profile: UserProfile
    not_before: datetime
    directions: dict[str, Direction]
    messages: list[dict[str, Any]] = field(default_factory=list)
    live_directions: set[str] = field(default_factory=set)


async def _week_ready(session: AsyncSession, user_id: int, week: int) -> bool:
    total, last_day, open_n = (await session.execute(
        select(func.count(), func.max(Checklist.week_day), func.count().filter(Checklist.closed_at.is_(None)))
        .where(Checklist.user_id == user_id, Checklist.program_week == week)
    )).one()
    return total == 7 and last_day == 7 and open_n == 0


async def close_due_weeks_detailed(session: AsyncSession, user_id: int, now: datetime) -> CloseWeeksResult:
    """Закрывает по порядку все недели, дедлайн последнего дня которых прошёл (под замком профиля)."""
    result = CloseWeeksResult()
    profile = await lock_profile(session, user_id)
    if profile is None:
        return result
    await get_rewards(session, user_id)  # порядок блокировок: профиль → награды → чек-листы (как в mark_line)
    while True:
        last = int(await session.scalar(select(func.max(ProgramWeek.program_week)).where(ProgramWeek.user_id == user_id)) or 0)
        week = last + 1
        if not await _week_ready(session, user_id, week):
            break
        closed, redraw = await _close_week(session, profile, week, now)
        if not closed:
            break
        result.weeks.append(week)
        result.redraw_checklist_ids.extend(redraw)
    result.redraw_checklist_ids = list(dict.fromkeys(result.redraw_checklist_ids))
    return result


async def close_due_weeks(session: AsyncSession, user_id: int, now: datetime) -> list[int]:
    return (await close_due_weeks_detailed(session, user_id, now)).weeks


async def _prev_week(session: AsyncSession, assignment_id: int, week: int) -> PrevWeek:
    prev = await session.scalar(
        select(DirectionWeek)
        .where(DirectionWeek.assignment_id == assignment_id, DirectionWeek.program_week < week,
               DirectionWeek.closed_at.is_not(None))
        .order_by(DirectionWeek.program_week.desc()).limit(1)
    )
    if prev is None:
        return PrevWeek()
    return PrevWeek(prev.per_week, prev.plan_b, prev.streak or 0, prev.low_streak or 0, prev.plan_b_streak or 0)


async def _close_week(session: AsyncSession, profile: UserProfile, week: int, now: datetime) -> tuple[bool, list[int]]:
    user_id = profile.user_id
    days, completed, excused, first, last = await week_totals(session, user_id, week)
    inserted = await session.scalar(
        insert(ProgramWeek)
        .values(user_id=user_id, program_week=week, stage=stage_of(week), first_report_date=first,
                last_report_date=last, days=days, completed_days=completed, excused_days=excused,
                summary={}, closed_at=now)
        .on_conflict_do_nothing(index_elements=[ProgramWeek.user_id, ProgramWeek.program_week])
        .returning(ProgramWeek.id)
    )
    if inserted is None:
        return False, []  # уже закрыта другим tick

    ctx = _Ctx(user_id, week, now, profile, morning_not_before(now, profile.timezone), await _directions(session))
    assignments = {a.id: a for a in (await session.scalars(
        select(Assignment).where(Assignment.user_id == user_id, Assignment.status.in_(LIVE_STATUSES))
        .order_by(Assignment.id).with_for_update().execution_options(populate_existing=True)
    )).all()}
    # фолбэк: активное назначение недели без строки условий (создаём по текущим условиям)
    for a in assignments.values():
        if a.status == "active" and a.starts_program_week <= week:
            await _upsert_direction_week(session, a, week, now, overwrite=False)
    await session.flush()
    rows = list((await session.scalars(
        select(DirectionWeek)
        .join(Direction, Direction.code == DirectionWeek.direction_code)
        .where(DirectionWeek.user_id == user_id, DirectionWeek.program_week == week)
        .order_by(Direction.position).with_for_update(of=DirectionWeek).execution_options(populate_existing=True)
    )).all())
    done_by_assignment = await week_done_counts(session, user_id, week)

    for dw in rows:
        a = await session.get(Assignment, dw.assignment_id, populate_existing=True)
        assert a is not None
        snap = a.level_snapshot
        # ускорение могло сняться по итогам прошлой недели уже после выдачи первого чек-листа этой
        accelerated = dw.accelerated and a.accelerated
        dw.accelerated = accelerated
        result = evaluate_week(WeekInput(
            per_week=dw.per_week, target=dw.target, plan_b=dw.plan_b, accelerated=accelerated,
            already_checkpointed=a.checkpoint_week is not None, done=done_by_assignment.get(a.id, 0),
            prev=await _prev_week(session, a.id, week), cadence=snap["cadence"],
            min_start=snap.get("min_start_per_week"), target_choices=tuple(snap.get("target_choices") or ()),
            has_plan_b=bool(snap.get("plan_b_text")), days=days - excused,
        ))
        dw.done, dw.success, dw.at_target = done_by_assignment.get(a.id, 0), result.success, result.at_target
        dw.streak, dw.low_streak, dw.plan_b_streak = result.streak, result.low_streak, result.plan_b_streak
        dw.outcome, dw.closed_at = result.outcome, now
        await session.flush()
        if result.success:
            await record_event(
                session, user_id=user_id, kind="week_goal_met", event_key=f"week_goal_met:{dw.id}", occurred_at=now,
                assignment_id=a.id, payload={"week": week, "direction": dw.direction_code, "done": dw.done,
                                             "per_week": dw.per_week},
            )
        if a.status == "active":
            await _consequences(session, ctx, a, dw, result)
    await session.flush()

    redraw: list[int] = []
    if ctx.live_directions:
        eff = await effective_week(session, user_id, now)
        if eff.started:
            redraw = await _transition(session, user_id, eff.week, now, live=True,
                                       extra_directions=ctx.live_directions)

    await _habit_checks(session, ctx, assignments)
    await _finish_week(session, ctx, rows, days, completed, excused)
    return True, redraw


async def _consequences(session: AsyncSession, ctx: _Ctx, a: Assignment, dw: DirectionWeek, result: WeekResult) -> None:
    now, week = ctx.now, ctx.week
    if result.drop_accelerated:
        a.accelerated = False
        await record_event(
            session, user_id=ctx.user_id, kind="accelerated_dropped", event_key=f"accelerated_dropped:{a.id}",
            occurred_at=now, assignment_id=a.id, payload={"week": week},
        )
    if result.checkpoint:
        await _on_checkpoint(session, ctx, a, dw)
    if result.offer is not None:
        await _create_offer(session, ctx, a, result.offer.kind, list(result.offer.options))


async def _create_offer(session: AsyncSession, ctx: _Ctx, a: Assignment, kind: str, options: list[str]) -> int | None:
    # итог недели посчитан по её условиям, а кнопки должны подходить к нынешним (они могли уже смениться)
    allowed = allowed_frequencies(a)
    if kind == "raise_frequency":
        current = a.personal_per_week or a.target_per_week or a.level_snapshot["target_per_week"]
        allowed = [n for n in allowed if n > current]
    options = [o for o in options if not o.startswith("f:") or int(o[2:]) in allowed]
    if kind == "raise_frequency" and not any(o.startswith("f:") for o in options):
        return None
    offer_id = await session.scalar(
        insert(ProgressOffer)
        .values(user_id=ctx.user_id, assignment_id=a.id, direction_code=a.direction_code, kind=kind,
                source_week=ctx.week, options=options, status="open")
        .on_conflict_do_nothing(index_elements=[ProgressOffer.assignment_id, ProgressOffer.kind,
                                                ProgressOffer.source_week])
        .returning(ProgressOffer.id)
    )
    if offer_id is None:
        return None
    await session.execute(
        update(ProgressOffer)
        .where(ProgressOffer.assignment_id == a.id, ProgressOffer.kind == kind, ProgressOffer.status == "open",
               ProgressOffer.id != offer_id)
        .values(status="expired")
    )
    offer = await session.get(ProgressOffer, offer_id, populate_existing=True)
    assert offer is not None
    body, markup = await render_offer(session, offer, a, ctx.directions[a.direction_code])
    ctx.messages.append({"kind": "offer", "ref_key": f"offer:{offer_id}", "body": body, "markup": markup})
    return offer_id


async def _checkpoint_cutoff(session: AsyncSession, level: Level | None, historical_position: int) -> int:
    if level is None:
        return 0
    if level.is_active:
        return level.position
    if level.key in RETIRED_LEVEL_KEYS:
        return 0
    if level.position == historical_position:
        return level.position
    # Ручное снятие сохраняет номер после перестановки. При старом техническом
    # переносе за пределы каталога поиск по-прежнему начинается с первого уровня.
    last_other_position = await session.scalar(select(func.max(Level.position)).where(
        Level.direction_code == level.direction_code, Level.id != level.id,
    ))
    return level.position if level.position <= (last_other_position or 0) + 1 else 0


async def _on_checkpoint(session: AsyncSession, ctx: _Ctx, a: Assignment, dw: DirectionWeek) -> None:
    now, week = ctx.now, ctx.week
    a.checkpoint_week = week
    await record_event(
        session, user_id=ctx.user_id, kind="checkpoint_reached", event_key=f"checkpoint_reached:{a.id}",
        occurred_at=now, assignment_id=a.id,
        payload={"direction": a.direction_code, "level_key": dw.level_key, "level_position": dw.level_position,
                 "week": week, "accelerated": dw.accelerated, "is_return": dw.is_return},
    )
    if a.return_of_assignment_id is not None:
        await _reconsolidate(session, ctx, a)
        return
    user_id, direction = ctx.user_id, a.direction_code
    current_level = await session.get(Level, a.level_id, populate_existing=True)
    levels = list((await session.scalars(
        select(Level).where(Level.direction_code == direction, Level.is_active.is_(True))
        .order_by(Level.position).execution_options(populate_existing=True)
    )).all())
    finished_ids = set((await session.scalars(
        select(Assignment.level_id).where(
            Assignment.user_id == user_id, Assignment.direction_code == direction,
            Assignment.return_of_assignment_id.is_(None),
            or_(Assignment.checkpoint_week.is_not(None),
                (Assignment.status == "closed") & Assignment.close_reason.in_(("consolidated", "replaced", "superseded"))),
        )
    )).all())
    finished_ids.add(a.level_id)
    cutoff = await _checkpoint_cutoff(session, current_level, dw.level_position)
    next_level = next((level for level in levels if level.position > cutoff and level.id not in finished_ids), None)
    remaining_main = any(
        level.tier == "main" and level.position > cutoff and level.id not in finished_ids
        for level in levels
    )
    if current_level and current_level.tier == "main" and not remaining_main:
        for kind in ("advanced_unlocked", "direction_main_completed"):
            await record_event(
                session, user_id=user_id, kind=kind, event_key=f"{kind}:{user_id}:{direction}", occurred_at=now,
                assignment_id=a.id, payload={"direction": direction, "week": week},
            )
    goal = ctx.profile.goal_short or ctx.profile.goal_long
    setup: Assignment | None = None
    if next_level is not None:
        try:
            setup = await create_next_assignment(session, user_id, next_level)
        except AssignmentError as error:
            log.warning("Не создана карточка следующего уровня: %s", describe_error(error))
    if next_level is not None and setup is not None:
        body, markup = await render_checkpoint(
            session, a, ctx.directions[direction], next_snap=setup.level_snapshot, setup_id=setup.id, goal=goal,
            praise=await choose_praise(session, user_id, "checkpoint"),
        )
        ctx.messages.append({"kind": "checkpoint", "ref_key": f"checkpoint:{a.id}", "body": body, "markup": markup,
                             "effect_id": EFFECT_PARTY})
        return
    if next_level is not None:
        return
    # следующего уровня нет: направление пройдено, задание уходит в закреплённые со следующей невыданной недели
    a.closes_at_week = max(await latest_week(session, user_id), week) + 1
    a.pending_close_reason = "consolidated"
    await record_event(
        session, user_id=user_id, kind="direction_completed", event_key=f"direction_completed:{user_id}:{direction}",
        occurred_at=now, assignment_id=a.id, payload={"direction": direction, "week": week},
    )
    finished = await session.scalar(
        select(func.count()).select_from(UserEvent).where(UserEvent.user_id == user_id,
                                                          UserEvent.kind == "direction_completed")
    )
    program_done = finished >= len(ctx.directions)
    if program_done:
        await record_event(
            session, user_id=user_id, kind="program_completed", event_key=f"program_completed:{user_id}",
            occurred_at=now, payload={"week": week},
        )
    body, markup = await render_checkpoint(
        session, a, ctx.directions[direction], next_snap=None, setup_id=None, goal=goal, program_done=program_done,
        praise=await choose_praise(session, user_id, "checkpoint"),
    )
    ctx.messages.append({"kind": "checkpoint", "ref_key": f"checkpoint:{a.id}", "body": body, "markup": markup,
                         "effect_id": EFFECT_PARTY})


async def _reconsolidate(session: AsyncSession, ctx: _Ctx, r: Assignment) -> None:
    """Чек-поинт копии-возврата: привычка снова закреплена, отложенное задание возвращается с прогрессом."""
    deferred = await session.scalar(
        select(Assignment).where(Assignment.user_id == ctx.user_id, Assignment.direction_code == r.direction_code,
                                 Assignment.status == "deferred").with_for_update()
    )
    r.pending_close_reason = "reconsolidated"
    if deferred is not None:
        eff = await effective_week(session, ctx.user_id, ctx.now)
        r.closes_at_week = deferred.resume_week = eff.week
        if eff.started:
            ctx.live_directions.add(r.direction_code)
    else:
        r.closes_at_week = max(await latest_week(session, ctx.user_id), ctx.week) + 1  # поддержание
    await record_event(
        session, user_id=ctx.user_id, kind="habit_reconsolidated", event_key=f"habit_reconsolidated:{r.id}",
        occurred_at=ctx.now, assignment_id=r.id,
        payload={"direction": r.direction_code, "week": ctx.week, "restores": deferred.id if deferred else None},
    )


async def _habit_checks(session: AsyncSession, ctx: _Ctx, assignments: dict[int, Assignment]) -> None:
    """Проверка закреплённых привычек: closed/consolidated, ушедшие из чек-листа не позже этой недели."""
    copy = aliased(Assignment)
    habits = list((await session.scalars(
        select(Assignment)
        .join(Direction, Direction.code == Assignment.direction_code)
        .where(
            Assignment.user_id == ctx.user_id, Assignment.status == "closed", Assignment.close_reason == "consolidated",
            Assignment.ended_week.is_not(None), Assignment.ended_week <= ctx.week,
            ~exists().where(copy.return_of_assignment_id == Assignment.id, copy.status.in_(
                ("setup", "scheduled", "active", "deferred"))),
        )
        .order_by(Direction.position, Assignment.id)
    )).all())
    created = 0
    for h in habits:
        check_id = await session.scalar(
            insert(HabitCheck).values(user_id=ctx.user_id, assignment_id=h.id, program_week=ctx.week, asked_at=ctx.now)
            .on_conflict_do_nothing(index_elements=[HabitCheck.assignment_id, HabitCheck.program_week])
            .returning(HabitCheck.id)
        )
        created += check_id is not None
    if not created:
        return
    # только что вставленные строки видны запросом в той же транзакции
    built = await render_habit_checks(session, ctx.user_id, ctx.week)
    if built is not None:
        ctx.messages.append({"kind": "habit_checks", "ref_key": f"habit_checks:{ctx.user_id}:{ctx.week}",
                             "body": built[0], "markup": built[1]})


async def _finish_week(
    session: AsyncSession, ctx: _Ctx, rows: list[DirectionWeek], days: int, completed: int, excused: int,
) -> None:
    user_id, week, now = ctx.user_id, ctx.week, ctx.now
    data = await build_week_summary_data(session, user_id, week)
    await session.execute(
        update(ProgramWeek).where(ProgramWeek.user_id == user_id, ProgramWeek.program_week == week)
        .values(summary=data)
    )
    payload = {
        "week": week, "stage": stage_of(week), "days": days, "completed_days": completed, "excused_days": excused,
        "directions": {
            d["code"]: {"done": d["done"], "per_week": d["per_week"], "success": d["success"],
                        "outcome": d["outcome"]}
            for d in data["directions"]
        },
    }
    await record_event(session, user_id=user_id, kind="week_closed", event_key=f"week_closed:{user_id}:{week}",
                       occurred_at=now, payload=payload)
    missed = await session.scalar(
        select(func.count()).select_from(ChecklistLine).join(Checklist, Checklist.id == ChecklistLine.checklist_id)
        .where(Checklist.user_id == user_id, Checklist.program_week == week, ChecklistLine.answered_by == "system",
               Checklist.excused_reason.is_(None))
    )
    # Выпавшие из-за сбоя дни не мешают идеальной неделе, но хотя бы один день должен остаться.
    if (days == 7 and excused < days and completed == days - excused and not missed
            and rows and all(dw.success for dw in rows)):
        await record_event(session, user_id=user_id, kind="perfect_week", event_key=f"perfect_week:{user_id}:{week}",
                           occurred_at=now, payload={"week": week})
    stage_data = data.get("stage_summary")
    if stage_data is not None:
        await record_event(
            session, user_id=user_id, kind="stage_completed", event_key=f"stage_completed:{user_id}:{stage_of(week)}",
            occurred_at=now, payload=stage_data,
        )
    await apply_week_rewards(session, user_id, week, now)  # очки, заморозка, достижения: до сборки итога недели
    body, markup = await render_week_summary(session, user_id, data)
    workout_notes = [d["workout_progress"] for d in data["directions"] if "workout_progress" in d]
    if workout_notes:
        body += "\n\n" + "\n".join(workout_notes)
    await enqueue_message(session, user_id=user_id, kind="week_summary", ref_key=f"week_summary:{user_id}:{week}",
                          body=body, reply_markup=markup, not_before=ctx.not_before)
    for message in ctx.messages:
        await enqueue_message(session, user_id=user_id, kind=message["kind"], ref_key=message["ref_key"],
                              body=message["body"], reply_markup=message["markup"], not_before=ctx.not_before,
                              effect_id=message.get("effect_id"))
    if stage_data is not None:
        await _enqueue_stage_outcome(session, ctx, stage_data)


async def _enqueue_stage_outcome(session: AsyncSession, ctx: _Ctx, stage_data: dict[str, Any]) -> None:
    """Итог этапа: картинка (sendPhoto), затем первый вопрос опроса. Уходят и при истёкшем доступе."""
    user_id, stage = ctx.user_id, stage_data["stage"]
    payload = await build_stage_payload(session, user_id, stage_data)
    caption = await text(session, "stage.caption", stage=stage, name=stage_data["name"],
                         done=stage_data["completed_days"], total=counted_days(stage_data))
    await enqueue_message(
        session, user_id=user_id, kind="stage_image", ref_key=f"stage_image:{user_id}:{stage}", body=caption,
        not_before=ctx.not_before, effect_id=EFFECT_PARTY, media="photo", payload=payload,
    )
    if question := await first_question(session, user_id, stage):  # None — опрос выключен или пуст
        _, body, markup = question
        await enqueue_message(session, user_id=user_id, kind="survey", ref_key=f"survey:{user_id}:{stage}",
                              body=body, reply_markup=markup, not_before=ctx.not_before)
    await notify_stage_completed(
        session, user_id, stage_data, now=ctx.now, not_before=ctx.not_before,
    )


# --- ответы пользователя ----------------------------------------------------------------------------------------------

@dataclass
class Followup:
    body: str
    reply_markup: InlineKeyboardMarkup | None = None


@dataclass
class OfferResult:
    status: str  # ok | expired | denied | already
    settle_text: str | None = None  # во что превратить сообщение с предложением
    reply_markup: InlineKeyboardMarkup | None = None  # оставшиеся кнопки (например, после «Советы»)
    redraw_checklist_ids: list[int] = field(default_factory=list)
    followups: list[Followup] = field(default_factory=list)


async def answer_offer(session: AsyncSession, user_id: int, offer_id: int, option: str, now: datetime) -> OfferResult:
    """Ответ на предложение. Изменения действуют с недели E (сразу, если неделя уже началась)."""
    if await lock_profile(session, user_id) is not None:
        await get_rewards(session, user_id)  # порядок блокировок: профиль → награды → предложение/чек-листы
    offer = await session.scalar(
        select(ProgressOffer).where(ProgressOffer.id == offer_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if offer is None or offer.user_id != user_id or option not in offer.options:
        return OfferResult("denied")
    if offer.status == "answered":
        return OfferResult("already")
    if offer.status == "expired":
        return OfferResult("expired")
    a = await session.scalar(
        select(Assignment).where(Assignment.id == offer.assignment_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    assert a is not None
    direction = await session.get(Direction, a.direction_code)
    assert direction is not None
    snap = a.level_snapshot

    if offer.kind == "habit_slipping":
        if a.status != "closed" or a.close_reason != "consolidated":
            offer.status = "expired"
            return OfferResult("expired")
        if option == "tips":
            offer.answer = "tips"
            markup = await offer_keyboard(session, offer.id, ["return"], snap)
            return OfferResult("ok", await render_tips(session, a, direction), markup)
        return await _return_habit(session, offer, a, now)

    if a.status != "active":
        offer.status = "expired"
        return OfferResult("expired")
    eff = await effective_week(session, user_id, now)
    terms: dict[str, Any] = {}
    if option.startswith("f:"):
        n = int(option[2:])
        if n not in allowed_frequencies(a):
            offer.status = "expired"
            return OfferResult("expired")
        terms["personal_per_week"] = n
        if snap["cadence"] == "weekly" and snap.get("target_choices") and snap.get("min_start_per_week") is None:
            # До изменения правил такие предложения могли изменить выбранную цель. Новые не выдаются.
            terms["target_per_week"] = n
        kind, key = "frequency_changed", f"frequency_changed:{offer.id}"
    elif option == "plan_b":
        terms["plan_b"] = True
        kind, key = "plan_b_started", f"plan_b_started:{offer.id}"
    elif option == "main":
        terms["plan_b"] = False
        kind, key = "plan_b_finished", f"plan_b_finished:{offer.id}"
    else:  # keep / stay
        kind = key = ""
    redraw: list[int] = []
    if terms:
        if eff.started:
            _apply_terms(a, terms)
            a.pending_terms = None
        else:
            a.pending_terms = {**(a.pending_terms or {}), **terms, "from_week": eff.week}
        await session.flush()
        await record_event(
            session, user_id=user_id, kind=kind, event_key=key, occurred_at=now, assignment_id=a.id,
            payload={"direction": a.direction_code, "option": option, "from_week": eff.week,
                     "immediate": eff.started},
        )
        if eff.started:
            redraw = await _transition(session, user_id, eff.week, now, live=True,
                                       extra_directions=[a.direction_code])
    offer.status, offer.answer, offer.answered_at = "answered", option, now
    settle = await settle_offer_text(session, option, snap, immediate=bool(terms) and eff.started)
    return OfferResult("ok", settle, None, redraw)


async def _return_habit(session: AsyncSession, offer: ProgressOffer, h: Assignment, now: datetime) -> OfferResult:
    """Возврат закреплённой привычки: копия в статусе scheduled с недели E; текущее задание уходит в deferred."""
    snap = h.level_snapshot
    busy = await session.scalar(
        select(exists().where(Assignment.user_id == h.user_id, Assignment.direction_code == h.direction_code,
                              Assignment.status.in_(("setup", "scheduled", "deferred"))))
    )
    if busy:
        markup = await offer_keyboard(session, offer.id, list(offer.options), snap)
        return OfferResult("ok", await text(session, "progress.settled.return_denied"), markup)
    eff = await effective_week(session, h.user_id, now)
    target = h.target_per_week or snap["target_per_week"]
    r = Assignment(
        user_id=h.user_id, direction_code=h.direction_code, level_id=h.level_id, level_snapshot=snap,
        status="scheduled", setup_step="done", target_per_week=target, personal_per_week=target,
        planned_weekdays=list(h.planned_weekdays or []), already_doing=False, plan_b=False,
        params=dict(h.params or {}), starts_program_week=eff.week, return_of_assignment_id=h.id,
    )
    session.add(r)
    await session.flush()
    await record_event(
        session, user_id=h.user_id, kind="habit_returned", event_key=f"habit_returned:{r.id}", occurred_at=now,
        assignment_id=r.id, payload={"direction": h.direction_code, "habit": h.id, "from_week": eff.week},
    )
    redraw: list[int] = []
    if eff.started:
        redraw = await _transition(session, h.user_id, eff.week, now, live=True, extra_directions=[h.direction_code])
    offer.status, offer.answer, offer.answered_at = "answered", "return", now
    settle = await settle_offer_text(session, "return", snap, immediate=eff.started)
    return OfferResult("ok", settle, None, redraw)


@dataclass
class HabitCheckResult:
    status: str  # ok | already | denied
    text: str | None = None  # новый текст сообщения проверки (все привычки недели)
    reply_markup: InlineKeyboardMarkup | None = None
    offer_id: int | None = None  # создано предложение «советы / возврат» (оно уйдёт через очередь)


async def answer_habit_check(
    session: AsyncSession, user_id: int, check_id: int, answer: str, now: datetime
) -> HabitCheckResult:
    """Ответ по привычке (y|s|n или yes|sometimes|no), один раз. Второе «Нет» подряд — предложение советов или возврата."""
    full = HABIT_CODES.get(answer)
    if full is None:
        return HabitCheckResult("denied")
    profile = await lock_profile(session, user_id)
    check = await session.scalar(
        select(HabitCheck).where(HabitCheck.id == check_id).with_for_update().execution_options(populate_existing=True)
    )
    if check is None or check.user_id != user_id or profile is None:
        return HabitCheckResult("denied")
    if check.answer is not None:
        built = await render_habit_checks(session, user_id, check.program_week)
        return HabitCheckResult("already", *(built or (None, None)))
    check.answer, check.answered_at = full, now
    await session.flush()
    await record_event(
        session, user_id=user_id, kind="habit_check_answered", event_key=f"habit_check_answered:{check.id}",
        occurred_at=now, assignment_id=check.assignment_id,
        payload={"answer": full, "week": check.program_week},
    )
    offer_id: int | None = None
    if full == "no":
        before = await session.scalar(
            select(HabitCheck.answer).where(HabitCheck.assignment_id == check.assignment_id,
                                            HabitCheck.program_week == check.program_week - 1)
        )
        if before == "no":
            offer_id = await _slipping_offer(session, profile, check, now)
    built = await render_habit_checks(session, user_id, check.program_week)
    body, markup = built if built else (None, None)
    return HabitCheckResult("ok", body, markup, offer_id)


async def _slipping_offer(session: AsyncSession, profile: UserProfile, check: HabitCheck, now: datetime) -> int | None:
    h = await session.get(Assignment, check.assignment_id)
    assert h is not None
    offer_id = await session.scalar(
        insert(ProgressOffer)
        .values(user_id=h.user_id, assignment_id=h.id, direction_code=h.direction_code, kind="habit_slipping",
                source_week=check.program_week, options=["tips", "return"], status="open")
        .on_conflict_do_nothing(index_elements=[ProgressOffer.assignment_id, ProgressOffer.kind,
                                                ProgressOffer.source_week])
        .returning(ProgressOffer.id)
    )
    if offer_id is None:
        return None
    await session.execute(
        update(ProgressOffer)
        .where(ProgressOffer.assignment_id == h.id, ProgressOffer.kind == "habit_slipping",
               ProgressOffer.status == "open", ProgressOffer.id != offer_id)
        .values(status="expired")
    )
    offer = await session.get(ProgressOffer, offer_id, populate_existing=True)
    assert offer is not None
    direction = await session.get(Direction, h.direction_code)
    assert direction is not None
    body, markup = await render_offer(session, offer, h, direction)
    await enqueue_message(session, user_id=h.user_id, kind="offer", ref_key=f"offer:{offer_id}", body=body,
                          reply_markup=markup, not_before=morning_not_before(now, profile.timezone))
    return offer_id
