"""Награды (этап 04): серия и заморозки, очки, статусы, достижения, похвала, пересборка.

Сервис не вызывает Telegram и не коммитит. Сообщения (веха, заморозка, статус, достижение) ставятся в bot_outbox.
Порядок блокировок: профиль → `user_rewards` → чек-лист → строка. `user_rewards` блокируется FOR UPDATE
(`get_rewards`), поэтому параллельные отметки одного пользователя выполняются по очереди. Все начисления
идемпотентны: ключи points_ledger и user_achievements выводятся из источника.
"""

import logging
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import (
    AccessPeriod,
    Assignment,
    BotOutbox,
    ChallengeCompletion,
    Checklist,
    ChecklistLine,
    Direction,
    DirectionWeek,
    PointsLedger,
    PraisePhrase,
    ProgramWeek,
    StreakDay,
    UserAchievement,
    UserEvent,
    UserProfile,
    UserRewards,
)
from natrium.services.events import record_event
from natrium.services.schedule import deadline_for, slot_for
from natrium.services.service_state import outage_excuses
from natrium.services.progression_outbox import enqueue_message, morning_not_before
from natrium.services.progression_rules import PrevWeek, WeekInput, inherited, STAGE_END_WEEKS, stage_of
from natrium.services.rewards_rules import (
    ACHIEVEMENT_BY_KEY,
    BREAK_DAYS,
    COMEBACK_FILLED_DAYS,
    EFFECT_PARTY,
    EXPLORER_CHALLENGES,
    HONEST_DAYS,
    FREEZE_PRICE,
    MAX_FREEZES,
    MILESTONE_ACHIEVEMENTS,
    MILESTONES,
    PERFECT_DAY_MIN_DONE,
    POINTS,
    SHOWN_CONTEXT_PREFIXES,
    STATUS_KEYS,
    days_word,
    next_status,
    status_for_points,
)
from natrium.services.texts import MONTHS_GENITIVE, load_texts, render

log = logging.getLogger(__name__)

EXCUSED_KIND = "excused_days"
STALE_DAYS_AFTER = timedelta(days=2)  # закрытые дни старше этого при накопившейся истории учитываются без уведомлений

_rng = random.Random()  # подменяется в тестах


# --- состояние -----------------------------------------------------------------------------------------

async def get_rewards(session: AsyncSession, user_id: int, *, lock: bool = True) -> UserRewards:
    """Состояние наград; создаётся лениво (INSERT … ON CONFLICT DO NOTHING, затем SELECT … FOR UPDATE)."""
    await session.execute(insert(UserRewards).values(user_id=user_id).on_conflict_do_nothing())
    stmt = select(UserRewards).where(UserRewards.user_id == user_id).execution_options(populate_existing=True)
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one()


async def _user_tz(session: AsyncSession, user_id: int) -> str:
    return (await session.scalar(select(UserProfile.timezone).where(UserProfile.user_id == user_id))) or "Europe/Moscow"


async def _notify(
    session: AsyncSession, user_id: int, *, kind: str, ref_key: str, body: str, now: datetime,
    immediate: bool, effect_id: str | None = None,
) -> None:
    """Сообщение награды: после действия пользователя — сразу, иначе с учётом ночного окна."""
    not_before = now if immediate else morning_not_before(now, await _user_tz(session, user_id))
    await enqueue_message(session, user_id=user_id, kind=kind, ref_key=ref_key, body=body, reply_markup=None,
                          not_before=not_before, effect_id=effect_id)


# --- серия -----------------------------------------------------------------------------------------------

@dataclass
class SettleResult:
    days: list[tuple[int, str]] = field(default_factory=list)  # (checklist_id, filled|frozen|broken|empty)
    milestones: list[int] = field(default_factory=list)
    comeback: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.days)


async def _day_state(session: AsyncSession, cl: Checklist) -> str:
    """filled | empty | missed | open — состояние чек-листа для серии. empty не продлевает и не рвёт."""
    required = await session.scalar(
        select(func.count()).select_from(ChecklistLine)
        .where(ChecklistLine.checklist_id == cl.id, ChecklistLine.required.is_(True))
    )
    if not required:
        return "empty"
    if cl.completed_at is not None:
        return "filled"
    if cl.excused_reason is not None:
        return "empty"
    if cl.closed_at is not None:
        return "missed"
    return "open"


async def settle_streak(
    session: AsyncSession, user_id: int, now: datetime, *, notify: bool = True,
    summary_checklist_id: int | None = None, immediate: bool = False, until_day_index: int | None = None,
) -> SettleResult:
    """Учитывает дни серии по порядку program_day_index до первого ещё открытого дня (под замком `user_rewards`).

    summary_checklist_id — чек-лист, чей итог дня сейчас будет показан: достижения этого дня попадают в итог, а не
    отдельным сообщением. immediate — сообщения не откладываются на утро (действие пользователя).
    """
    r = await get_rewards(session, user_id)
    stmt = (
        select(Checklist).where(Checklist.user_id == user_id, Checklist.program_day_index > r.settled_day_index)
        .order_by(Checklist.program_day_index).execution_options(populate_existing=True)
    )
    if until_day_index is not None:
        stmt = stmt.where(Checklist.program_day_index <= until_day_index)
    result = SettleResult()
    unsettled = list((await session.scalars(stmt)).all())
    stale_before = now - STALE_DAYS_AFTER
    stale = [cl for cl in unsettled if (cl.closed_at or cl.deadline_at) < stale_before]
    quiet_stale = len(stale) > 1  # накопилась история (деплой, простой): старые дни учитываем молча
    for cl in unsettled:
        state = await _day_state(session, cl)
        if state == "open":
            break  # день ещё идёт: порядок важен, следующие дни не учитываем
        day_notify = notify and not (quiet_stale and (cl.closed_at or cl.deadline_at) < stale_before)
        await _apply_day(session, r, cl, state, now, result, notify=day_notify,
                         summary_checklist_id=summary_checklist_id, immediate=immediate)
    await session.flush()
    return result


async def _apply_day(
    session: AsyncSession, r: UserRewards, cl: Checklist, state: str, now: datetime, result: SettleResult, *,
    notify: bool, summary_checklist_id: int | None, immediate: bool,
) -> None:
    user_id = r.user_id
    if r.last_report_date is not None:
        gap = (cl.report_date - r.last_report_date).days - 1
        if gap > 0:  # дни без чек-листа: нет доступа или простой после дедлайна
            gap -= await _outage_gap_days(session, user_id, r.last_report_date, cl.report_date)
        if gap > 0:
            r.missed_run += gap
            r.filled_run = 0
    shown_here = cl.id == summary_checklist_id
    context = f"checklist:{cl.id}" if shown_here else f"streak_day:{cl.id}"
    source = f"checklist:{cl.id}"

    if state == "filled":
        status = "filled"
        r.streak += 1
        r.best_streak = max(r.best_streak, r.streak)
        if r.streak == 1:
            r.run_start_checklist_id = cl.id
        if r.missed_run >= BREAK_DAYS:
            r.comeback_armed, r.filled_run = True, 0
        r.filled_run += 1
        r.missed_run = 0
        r.honest_run += 1
        await unlock(session, user_id, "first_step", source_key=source, context=context, now=now, notify=notify,
                     immediate=immediate)
        if r.honest_run >= HONEST_DAYS:
            await unlock(session, user_id, "honest", source_key=source, context=context, now=now, notify=notify,
                         immediate=immediate)
        if r.comeback_armed and r.filled_run >= COMEBACK_FILLED_DAYS:
            r.comeback_armed = False
            await _comeback(session, r, cl, now, result, notify=notify, context=context, immediate=immediate)
        if r.streak in MILESTONES:
            await _milestone(session, r, cl, now, result, notify=notify, immediate=immediate)
    elif state == "empty":
        status = "empty"
    elif r.freezes > 0:  # пропущенный закрытый день: заморозка спасает серию
        status = "frozen"
        r.freezes -= 1
        r.missed_run += 1
        r.filled_run = r.honest_run = 0
        recorded = await record_event(
            session, user_id=user_id, kind="freeze_used", event_key=f"freeze_used:{cl.id}", occurred_at=now,
            report_date=cl.report_date, checklist_id=cl.id, payload={"left": r.freezes},
        )
        if recorded and notify:
            await _notify_freeze(session, r, cl, now)
    else:
        status = "broken"
        r.streak, r.run_start_checklist_id = 0, None
        r.missed_run += 1
        r.filled_run = r.honest_run = 0
    r.settled_day_index = cl.program_day_index
    r.last_report_date = cl.report_date
    await session.execute(
        insert(StreakDay)
        .values(user_id=user_id, checklist_id=cl.id, program_day_index=cl.program_day_index,
                report_date=cl.report_date, status=status, streak_after=r.streak, freezes_after=r.freezes)
        .on_conflict_do_nothing(index_elements=[StreakDay.checklist_id])
    )
    result.days.append((cl.id, status))


async def _outage_gap_days(session: AsyncSession, user_id: int, after: date, before: date) -> int:
    """Сколько дат без чек-листа между after и before выпало из-за простоя (при открытом доступе)."""
    profile = await session.get(UserProfile, user_id)
    if profile is None or profile.checklist_mode is None or profile.checklist_time is None:
        return 0
    periods = (await session.execute(
        select(AccessPeriod.starts_at, AccessPeriod.ends_at).where(AccessPeriod.user_id == user_id)
    )).all()
    count, day = 0, after + timedelta(days=1)
    while day < before:
        slot = slot_for(day, profile.checklist_mode, profile.checklist_time, profile.timezone)
        if (any(p.starts_at <= slot and (p.ends_at is None or slot < p.ends_at) for p in periods)
                and await outage_excuses(session, slot, deadline_for(day, profile.checklist_mode, profile.timezone))):
            count += 1
        day += timedelta(days=1)
    return count


async def notify_excused(session: AsyncSession, user_id: int, report_date: date, now: datetime) -> None:
    """Одно сообщение о незасчитанных днях: пока прежнее не ушло, новые даты дописываются в него."""
    pending = await session.scalar(
        select(BotOutbox).where(BotOutbox.user_id == user_id, BotOutbox.kind == EXCUSED_KIND,
                                BotOutbox.state == "pending")
        .order_by(BotOutbox.id.desc()).limit(1).with_for_update().execution_options(populate_existing=True)
    )
    days = sorted({report_date.isoformat(), *(pending.payload["dates"] if pending else ())})
    names = [f"{d.day} {MONTHS_GENITIVE[d.month - 1]}" for d in map(date.fromisoformat, days)]
    t = await load_texts(session, ["rewards.excused.one", "rewards.excused.many", "rewards.excused.keep"])
    if len(names) == 1:
        body = render(t["rewards.excused.one"], date=names[0])
    else:
        body = render(t["rewards.excused.many"], list=", ".join(names))
    if await display_streak(session, user_id):  # без серии обещать, что она на месте, нечего
        body += " " + render(t["rewards.excused.keep"])
    if pending is not None:
        pending.body, pending.payload = body, {"dates": days}
        return
    await enqueue_message(
        session, user_id=user_id, kind=EXCUSED_KIND, ref_key=f"excused:{user_id}:{report_date.isoformat()}", body=body,
        not_before=morning_not_before(now, await _user_tz(session, user_id)), payload={"dates": days},
    )


async def _notify_freeze(session: AsyncSession, r: UserRewards, cl: Checklist, now: datetime) -> None:
    key = "rewards.freeze_used" if r.freezes > 0 else "rewards.freeze_used_last"
    body = render((await load_texts(session, [key]))[key], left=r.freezes)
    await _notify(session, r.user_id, kind="freeze", ref_key=f"freeze_used:{cl.id}", body=body, now=now,
                  immediate=False)


async def _milestone(
    session: AsyncSession, r: UserRewards, cl: Checklist, now: datetime, result: SettleResult, *,
    notify: bool, immediate: bool,
) -> None:
    n = r.streak
    recorded = await record_event(
        session, user_id=r.user_id, kind="streak_milestone",
        event_key=f"streak_milestone:{r.user_id}:{r.run_start_checklist_id}:{n}", occurred_at=now,
        report_date=cl.report_date, checklist_id=cl.id, payload={"streak": n},
    )
    if not recorded:
        return
    result.milestones.append(n)
    ach_key = MILESTONE_ACHIEVEMENTS.get(n)
    achievement_line = ""
    if ach_key and await unlock(session, r.user_id, ach_key, source_key=f"milestone:{r.user_id}:{n}",
                                context=f"milestone:{n}", now=now, notify=False):
        achievement_line = "\n\n" + await achievement_text(session, ach_key)
    if not notify:
        return
    t = await load_texts(session, ["rewards.milestone"])
    body = render(t["rewards.milestone"], n=n, days=days_word(n), raw={"achievement": achievement_line})
    await _notify(session, r.user_id, kind="milestone", ref_key=f"milestone:{r.user_id}:{r.run_start_checklist_id}:{n}",
                  body=body.rstrip(), now=now, immediate=immediate, effect_id=EFFECT_PARTY)


async def _comeback(
    session: AsyncSession, r: UserRewards, cl: Checklist, now: datetime, result: SettleResult, *,
    notify: bool, context: str, immediate: bool,
) -> None:
    result.comeback = True
    await award(session, r.user_id, reason="comeback", key=f"comeback:{cl.id}", now=now, notify=notify,
                immediate=immediate, rewards=r, report_date=cl.report_date, program_week=cl.program_week,
                checklist_id=cl.id)
    await record_event(
        session, user_id=r.user_id, kind="comeback", event_key=f"comeback:{r.user_id}:{cl.id}", occurred_at=now,
        report_date=cl.report_date, checklist_id=cl.id, payload={"filled_run": r.filled_run},
    )
    await unlock(session, r.user_id, "comeback", source_key=f"comeback:{cl.id}", context=context, now=now,
                 notify=notify, immediate=immediate)


async def display_streak(session: AsyncSession, user_id: int) -> int:
    """Серия для показа: учтённая плюс подряд идущие заполненные, но ещё не учтённые дни (открытый день не рвёт)."""
    r = await get_rewards(session, user_id, lock=False)
    unsettled = (await session.scalars(
        select(Checklist).where(Checklist.user_id == user_id, Checklist.program_day_index > r.settled_day_index)
        .order_by(Checklist.program_day_index).execution_options(populate_existing=True)
    )).all()
    extra = 0
    for cl in unsettled:
        state = await _day_state(session, cl)
        if state == "filled":
            extra += 1
        elif state == "missed":
            break
    return r.streak + extra


# --- очки, статусы --------------------------------------------------------------------------------------------

async def award(
    session: AsyncSession, user_id: int, *, reason: str, key: str, now: datetime, points: int | None = None,
    notify: bool = True, immediate: bool = False, rewards: UserRewards | None = None, context: str | None = None,
    report_date: date | None = None, program_week: int | None = None, checklist_id: int | None = None,
    line_id: int | None = None, assignment_id: int | None = None, payload: dict[str, Any] | None = None,
) -> bool:
    """Начисление очков. True — начислено сейчас, False — ключ уже был (повтор ничего не меняет)."""
    amount = POINTS[reason] if points is None else points
    r = rewards or await get_rewards(session, user_id)
    inserted = await session.scalar(
        insert(PointsLedger)
        .values(user_id=user_id, event_key=key, reason=reason, points=amount, report_date=report_date,
                program_week=program_week, checklist_id=checklist_id, line_id=line_id, assignment_id=assignment_id,
                payload=payload or {}, created_at=now)
        .on_conflict_do_nothing(index_elements=[PointsLedger.event_key])
        .returning(PointsLedger.id)
    )
    if inserted is None:
        return False
    r.points += amount
    await _check_status(session, r, now, notify=notify, immediate=immediate)
    if reason == "challenge":
        done = await session.scalar(
            select(func.count()).select_from(ChallengeCompletion).where(ChallengeCompletion.user_id == user_id)
        )
        if (done or 0) >= EXPLORER_CHALLENGES:
            await unlock(session, user_id, "explorer", source_key=key, context=context or f"challenge:{program_week}",
                         now=now, notify=notify, immediate=immediate)
    return True


async def purchase_freeze(
    session: AsyncSession, user_id: int, *, key: str, now: datetime,
    expected_points: int, expected_freezes: int,
) -> bool:
    """Списание и пополнение запаса под блокировкой наград."""
    r = await get_rewards(session, user_id)
    if r.freezes != expected_freezes or r.points != expected_points:
        return False
    if r.freezes >= MAX_FREEZES or r.points < FREEZE_PRICE:
        return False
    inserted = await session.scalar(
        insert(PointsLedger)
        .values(user_id=user_id, event_key=key, reason="freeze_purchase",
                points=-FREEZE_PRICE, created_at=now)
        .on_conflict_do_nothing(index_elements=[PointsLedger.event_key])
        .returning(PointsLedger.id)
    )
    if inserted is None:
        return False
    r.points -= FREEZE_PRICE
    r.spent_points += FREEZE_PRICE
    r.freezes += 1
    await session.flush()
    return True


async def _check_status(session: AsyncSession, r: UserRewards, now: datetime, *, notify: bool, immediate: bool) -> None:
    new = status_for_points(r.earned_points)
    old_index, new_index = STATUS_KEYS.index(r.status_key), STATUS_KEYS.index(new)
    if new_index <= old_index:
        return
    for key in STATUS_KEYS[old_index + 1:new_index + 1]:
        await record_event(
            session, user_id=r.user_id, kind="status_reached", event_key=f"status_reached:{r.user_id}:{key}",
            occurred_at=now, payload={"status": key, "points": r.earned_points},
        )
    r.status_key = new
    if notify:
        t = await load_texts(session, ["rewards.status_reached", f"status.{new}"])
        body = render(t["rewards.status_reached"], status=t[f"status.{new}"], points=r.earned_points)
        await _notify(session, r.user_id, kind="status", ref_key=f"status:{r.user_id}:{new}", body=body, now=now,
                      immediate=immediate, effect_id=EFFECT_PARTY)


async def award_prep_step(session: AsyncSession, a: Assignment, now: datetime, *, immediate: bool = True) -> bool:
    """+20 за подготовительный шаг уровня (один раз на назначение)."""
    return await award(session, a.user_id, reason="prep_step", key=f"pts:prep:{a.id}", now=now, immediate=immediate,
                       assignment_id=a.id, payload={"direction": a.direction_code})


# --- достижения ------------------------------------------------------------------------------------------------------

async def unlock(
    session: AsyncSession, user_id: int, key: str, *, source_key: str, context: str, now: datetime,
    notify: bool = True, immediate: bool = False,
) -> bool:
    """Открывает достижение (один раз). Уведомление: итог дня (checklist:), итог недели (week:), сообщение вехи
    (milestone:) либо отдельное сообщение `achievement:<user>:<key>` для остальных контекстов."""
    if key not in ACHIEVEMENT_BY_KEY:
        raise ValueError(f"Неизвестное достижение: {key}")
    inserted = await session.scalar(
        insert(UserAchievement)
        .values(user_id=user_id, achievement_key=key, unlocked_at=now, source_key=source_key, context=context)
        .on_conflict_do_nothing(index_elements=[UserAchievement.user_id, UserAchievement.achievement_key])
        .returning(UserAchievement.id)
    )
    if inserted is None:
        return False
    await record_event(
        session, user_id=user_id, kind="achievement_unlocked", event_key=f"achievement_unlocked:{user_id}:{key}",
        occurred_at=now, payload={"achievement": key, "context": context, "source": source_key},
    )
    if notify and not context.startswith(SHOWN_CONTEXT_PREFIXES):
        await _notify(session, user_id, kind="achievement", ref_key=f"achievement:{user_id}:{key}",
                      body=await achievement_text(session, key), now=now, immediate=immediate)
    return True


async def achievement_texts(session: AsyncSession, key: str) -> tuple[str, str]:
    t = await load_texts(session, [f"ach.{key}.title", f"ach.{key}.condition"])
    return t[f"ach.{key}.title"], t[f"ach.{key}.condition"]


async def achievement_text(session: AsyncSession, key: str) -> str:
    """Строка «🏆 Новое достижение: …» (для итогов и отдельного сообщения)."""
    title, condition = await achievement_texts(session, key)
    t = await load_texts(session, ["rewards.achievement"])
    return render(t["rewards.achievement"], icon=ACHIEVEMENT_BY_KEY[key].icon, title=title, condition=condition)


async def achievements_in_context(session: AsyncSession, user_id: int, context: str) -> list[str]:
    return list((await session.scalars(
        select(UserAchievement.achievement_key)
        .where(UserAchievement.user_id == user_id, UserAchievement.context == context)
        .order_by(UserAchievement.id)
    )).all())


@dataclass(frozen=True)
class AchievementView:
    key: str
    icon: str
    title: str
    condition: str
    unlocked_at: datetime | None


async def list_achievements(session: AsyncSession, user_id: int) -> list[AchievementView]:
    """Все 18 достижений в порядке brief с признаком «открыто» (для экрана «Достижения»)."""
    unlocked = {
        k: at for k, at in (await session.execute(
            select(UserAchievement.achievement_key, UserAchievement.unlocked_at).where(UserAchievement.user_id == user_id)
        )).all()
    }
    result = []
    for a in sorted(ACHIEVEMENT_BY_KEY.values(), key=lambda x: x.order):
        title, condition = await achievement_texts(session, a.key)
        result.append(AchievementView(a.key, a.icon, title, condition, unlocked.get(a.key)))
    return result


# --- итоги, очки за период --------------------------------------------------------------------------------------------

async def points_for_checklist(session: AsyncSession, checklist_id: int) -> int:
    return int(await session.scalar(
        select(func.coalesce(func.sum(PointsLedger.points), 0)).where(PointsLedger.checklist_id == checklist_id)
    ) or 0)


async def points_for_week(session: AsyncSession, user_id: int, week: int) -> int:
    return int(await session.scalar(
        select(func.coalesce(func.sum(PointsLedger.points), 0))
        .where(PointsLedger.user_id == user_id, PointsLedger.program_week == week)
    ) or 0)


@dataclass(frozen=True)
class RewardsOverview:
    points: int
    status_key: str
    status_title: str
    next_status_title: str | None
    next_status_points: int | None
    streak: int  # для показа (см. display_streak)
    best_streak: int
    freezes: int
    available_points: int


async def rewards_overview(session: AsyncSession, user_id: int) -> RewardsOverview:
    """Очки, статус, серия, заморозки — для экранов «Статистика» и «Достижения» и итогов."""
    r = await get_rewards(session, user_id, lock=False)
    nxt = next_status(r.earned_points)
    keys = [f"status.{r.status_key}"] + ([f"status.{nxt[0]}"] if nxt else [])
    t = await load_texts(session, keys)
    streak = await display_streak(session, user_id)
    return RewardsOverview(
        r.earned_points, r.status_key, t[f"status.{r.status_key}"], t[f"status.{nxt[0]}"] if nxt else None,
        nxt[1] if nxt else None, streak, max(r.best_streak, streak), r.freezes, r.points,
    )


@dataclass(frozen=True)
class CheckpointProgress:
    direction: str
    emoji: str
    title: str  # название направления
    level_title: str
    kind: str  # weeks | raise | plan_b
    weeks_left: int  # для kind=weeks: сколько успешных недель на цели осталось
    per_week: int
    target: int
    accelerated: bool


async def checkpoint_progress(session: AsyncSession, user_id: int) -> list[CheckpointProgress]:
    """«До чек-поинта» по каждому направлению с действующим заданием (для итога дня и меню «Статистика»).

    Серия успешных недель берётся из последней закрытой недели того же назначения при той же частоте и режиме
    (`progression_rules.inherited`). Обычный чек-поинт — 2 успешные недели на цели, ускоренный — одна.
    """
    from natrium.services.assignments import week_target  # поздний импорт: цикл services

    rows = (await session.execute(
        select(Assignment, Direction)
        .join(Direction, Direction.code == Assignment.direction_code)
        .where(Assignment.user_id == user_id, Assignment.status == "active", Assignment.checkpoint_week.is_(None))
        .order_by(Direction.position)
    )).all()
    result = []
    for a, direction in rows:
        snap = a.level_snapshot
        per_week, target = week_target(a), a.target_per_week or snap["target_per_week"]
        prev = await session.scalar(
            select(DirectionWeek).where(DirectionWeek.assignment_id == a.id, DirectionWeek.closed_at.is_not(None))
            .order_by(DirectionWeek.program_week.desc()).limit(1)
        )
        prev_week = PrevWeek(prev.per_week, prev.plan_b, prev.streak or 0) if prev else PrevWeek()
        if a.plan_b:
            kind, left = "plan_b", 0
        elif per_week < target:
            kind, left = "raise", 0
        else:
            have = inherited(WeekInput(
                per_week=per_week, target=target, plan_b=False, accelerated=a.accelerated,
                already_checkpointed=False, done=0, prev=prev_week))[0]
            kind, left = "weeks", max((1 if a.accelerated else 2) - have, 0)
        result.append(CheckpointProgress(direction.code, direction.emoji, direction.title, snap["title"], kind, left,
                                         per_week, target, a.accelerated))
    return result


# --- похвала --------------------------------------------------------------------------------------------------------------

async def choose_praise(session: AsyncSession, user_id: int, set_key: str) -> str | None:
    """Случайная активная фраза набора, не равная последней показанной этому пользователю (пишет last_praise)."""
    phrases = (await session.execute(
        select(PraisePhrase.id, PraisePhrase.text)
        .where(PraisePhrase.set_key == set_key, PraisePhrase.is_active.is_(True)).order_by(PraisePhrase.position)
    )).all()
    if not phrases:
        return None
    r = await get_rewards(session, user_id)
    last = (r.last_praise or {}).get(set_key)
    pool = [p for p in phrases if p.id != last] or phrases
    chosen = _rng.choice(pool)
    r.last_praise = {**(r.last_praise or {}), set_key: chosen.id}
    return chosen.text


# --- неделя -----------------------------------------------------------------------------------------------------------------

async def _week_events(session: AsyncSession, user_id: int, kind: str, week: int) -> list[UserEvent]:
    return list((await session.scalars(
        select(UserEvent)
        .where(UserEvent.user_id == user_id, UserEvent.kind == kind, UserEvent.payload["week"].astext == str(week))
        .order_by(UserEvent.id)
    )).all())


async def apply_week_rewards(session: AsyncSession, user_id: int, week: int, now: datetime, *, notify: bool = True) -> None:
    """Награды закрытой недели по событиям этапа 03: цели, чек-поинты, заморозка, достижения. Идемпотентно.

    Достижения недели показывает итог недели (context `week:<n>`). notify=False — без сообщений (пересборка).
    """
    r = await get_rewards(session, user_id)
    context = f"week:{week}"
    for e in await _week_events(session, user_id, "week_goal_met", week):
        dw_id = int(e.event_key.rsplit(":", 1)[1])
        await award(session, user_id, reason="week_goal", key=f"pts:week_goal:{dw_id}", now=now, notify=notify,
                    rewards=r, program_week=week, assignment_id=e.assignment_id,
                    payload={"direction": e.payload.get("direction")})
    for e in await _week_events(session, user_id, "checkpoint_reached", week):
        if e.assignment_id is None:
            continue
        await award(session, user_id, reason="checkpoint", key=f"pts:checkpoint:{e.assignment_id}", now=now,
                    notify=notify, rewards=r, program_week=week, assignment_id=e.assignment_id,
                    payload={"direction": e.payload.get("direction"), "level_position": e.payload.get("level_position")})
        direction = e.payload.get("direction")
        if e.payload.get("level_position") == 1 and not e.payload.get("is_return") and direction:
            await unlock(session, user_id, f"first_checkpoint_{direction}", source_key=e.event_key, context=context,
                         now=now, notify=notify)
    for e in await _week_events(session, user_id, "direction_main_completed", week):
        await unlock(session, user_id, f"mastery_{e.payload['direction']}", source_key=e.event_key, context=context,
                     now=now, notify=notify)
    if await session.scalar(select(func.count()).select_from(UserEvent).where(
            UserEvent.event_key == f"perfect_week:{user_id}:{week}")):
        capped = r.freezes >= MAX_FREEZES
        recorded = await record_event(
            session, user_id=user_id, kind="freeze_awarded", event_key=f"freeze_awarded:{user_id}:{week}",
            occurred_at=now, payload={"week": week, "capped": capped},
        )
        if recorded and not capped:
            r.freezes += 1
    goals = (await session.execute(
        select(func.count(), func.count().filter(DirectionWeek.success.is_(True)))
        .where(DirectionWeek.user_id == user_id, DirectionWeek.program_week == week)
    )).one()
    if goals[0] >= 1 and goals[0] == goals[1]:
        await unlock(session, user_id, "perfect_week", source_key=f"perfect_week:{user_id}:{week}", context=context,
                     now=now, notify=notify)
    if week in STAGE_END_WEEKS:
        stage = stage_of(week)
        if await session.scalar(select(func.count()).select_from(UserEvent).where(
                UserEvent.event_key == f"stage_completed:{user_id}:{stage}")):
            await unlock(session, user_id, f"stage_{stage}", source_key=f"stage_completed:{user_id}:{stage}",
                         context=context, now=now, notify=notify)
    await session.flush()


# --- пересборка ---------------------------------------------------------------------------------------------------------------

@dataclass
class RebuildReport:
    points: int
    streak: int
    best_streak: int
    freezes: int
    achievements: int


async def rebuild_rewards(session: AsyncSession, user_id: int, now: datetime) -> RebuildReport:
    """Идемпотентный проход по истории пользователя: очки, серия, заморозки, достижения — без сообщений.

    Для пользователей, жившим до этапа 04, и демоданных. Недели обрабатываются по порядку: дни серии до конца
    недели, затем награды недели (как в живом проходе). Повторный вызов ничего не меняет.
    """
    from natrium.services.progression import lock_profile  # поздний импорт: цикл services

    await lock_profile(session, user_id)
    r = await get_rewards(session, user_id)
    quiet = dict(notify=False, rewards=r)

    lines = (await session.execute(
        select(ChecklistLine, Checklist)
        .join(Checklist, Checklist.id == ChecklistLine.checklist_id)
        .where(Checklist.user_id == user_id, ChecklistLine.answer == "done", ChecklistLine.answered_by == "user")
        .order_by(ChecklistLine.id)
    )).all()
    for line, cl in lines:
        reason = "daily_done" if line.kind == "daily" else "weekly_done"
        await award(session, user_id, reason=reason, key=f"pts:line:{line.id}", now=line.answered_at or now,
                    report_date=cl.report_date, program_week=cl.program_week, checklist_id=cl.id, line_id=line.id,
                    assignment_id=line.assignment_id, **quiet)
    for cl in (await session.scalars(
            select(Checklist).where(Checklist.user_id == user_id).order_by(Checklist.program_day_index)
            .execution_options(populate_existing=True))).all():
        stamp = cl.completed_at or now
        if await perfect_day_reached(session, cl.id):
            await award(session, user_id, reason="perfect_day", key=f"pts:perfect_day:{cl.id}", now=stamp,
                        report_date=cl.report_date, program_week=cl.program_week, checklist_id=cl.id, **quiet)
        required = await session.scalar(select(func.count()).select_from(ChecklistLine).where(
            ChecklistLine.checklist_id == cl.id, ChecklistLine.required.is_(True)))
        if cl.completed_at is not None and required:
            await award(session, user_id, reason="checklist_filled", key=f"pts:filled:{cl.id}", now=stamp,
                        report_date=cl.report_date, program_week=cl.program_week, checklist_id=cl.id, **quiet)
    for e in (await session.scalars(
            select(UserEvent).where(UserEvent.user_id == user_id, UserEvent.kind == "prep_step_done")
            .order_by(UserEvent.id))).all():
        if e.assignment_id is not None:
            await award(session, user_id, reason="prep_step", key=f"pts:prep:{e.assignment_id}", now=e.occurred_at,
                        assignment_id=e.assignment_id, **quiet)
    for c in (await session.scalars(
            select(ChallengeCompletion).where(ChallengeCompletion.user_id == user_id)
            .order_by(ChallengeCompletion.program_week, ChallengeCompletion.id))).all():
        await award(session, user_id, reason="challenge",
                    key=f"pts:challenge:{user_id}:{c.program_week}:{c.direction_code}", points=c.points,
                    now=c.completed_at, program_week=c.program_week, **quiet)
    for week in (await session.scalars(
            select(ProgramWeek.program_week).where(ProgramWeek.user_id == user_id).order_by(ProgramWeek.program_week)
    )).all():
        await settle_streak(session, user_id, now, notify=False, until_day_index=week * 7)
        closed_at = await session.scalar(
            select(ProgramWeek.closed_at).where(ProgramWeek.user_id == user_id, ProgramWeek.program_week == week))
        await apply_week_rewards(session, user_id, week, closed_at or now, notify=False)
    await settle_streak(session, user_id, now, notify=False)
    # сумма очков — строго по журналу (на случай начислений до пересборки)
    total, spent = (await session.execute(
        select(func.coalesce(func.sum(PointsLedger.points), 0),
               func.coalesce(-func.sum(PointsLedger.points).filter(PointsLedger.reason == "freeze_purchase"), 0))
        .where(PointsLedger.user_id == user_id)
    )).one()
    r.points = total
    r.spent_points = spent
    r.status_key = status_for_points(r.earned_points)
    await session.flush()
    count = int(await session.scalar(
        select(func.count()).select_from(UserAchievement).where(UserAchievement.user_id == user_id)) or 0)
    return RebuildReport(r.points, r.streak, r.best_streak, r.freezes, count)


async def perfect_day_reached(session: AsyncSession, checklist_id: int) -> bool:
    """Идеальный день: все обязательные строки «сделано» и строк «сделано» не меньше трёх."""
    required, required_done, done = (await session.execute(
        select(
            func.count().filter(ChecklistLine.required.is_(True)),
            func.count().filter(ChecklistLine.required.is_(True), ChecklistLine.answer == "done"),
            func.count().filter(ChecklistLine.answer == "done"),
        ).where(ChecklistLine.checklist_id == checklist_id)
    )).one()
    return bool(required) and required == required_done and done >= PERFECT_DAY_MIN_DONE
