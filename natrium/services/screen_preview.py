"""Экраны Mini App для предпросмотра в админке: настоящий `habit_screen` на ученике-образце.

Всё происходит в транзакции, которая откатывается всегда: образец и черновые правки (`prepare`) в базе не остаются.
Образец создаётся прямыми вставками, а не сервисами программы: так быстрее, и общие строки каталога не блокируются
(вставки берут на них только KEY SHARE по внешним ключам). Telegram не вызывается.
"""

import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from natrium.models import (
    AccessPeriod, Assignment, Checklist, ChecklistLine, ContentItem, ContentProgress, Direction, DirectionWeek,
    FoodJournalEntry, Level, StreakDay, TelegramUser, UserAchievement, UserProfile, UserRewards,
)
from natrium.services import assignments as asg
from natrium.services import content, food_journal, schedule
from natrium.services.checklists import compose_line
from natrium.services.habit_actions import Card, HabitContext, HabitError, Page, Screen
from natrium.services.habit_screens import habit_screen
from natrium.services.habit_setup import setup_target
from natrium.services.level_variants import MAIN_VARIANT, VARIANT_OPTIONS
from natrium.services.rewards_rules import status_for_points

ACTIVE = "active"
NEW_STEPS = ("timezone", "mode", "time", "goal_long", "goal_short", "tasks", "prep", "done")

TIMEZONE = "Europe/Moscow"
CHECKLIST_TIME = time(8, 30)
# Личные параметры образца для подстановок {wake_window} и {bedtime}.
PARAMS = {"wake_window_start": "07:00", "bedtime": "23:00"}
GOALS = {"goal_long": "Больше энергии и спокойный режим", "goal_short": "Закрепить базовые привычки"}
OPEN_DAY = 17  # номер открытого дня программы: третья неделя
FROZEN_DAY = 8


@dataclass(frozen=True)
class PreviewView:
    id: str
    page: Page
    target: str | None = None  # обычный target экрана или "@task", "@setup", "@path", "@topic", "@month"
    student: str = ACTIVE  # "active" или "new:<шаг>" из NEW_STEPS


Prepare = Callable[[AsyncSession], Awaitable[None]]
# То, что зависит от самого образца (например, его опрос): вызывается перед сборкой каждого экрана.
Arrange = Callable[[HabitContext, PreviewView], Awaitable[None]]


@dataclass
class _Sample:
    user_id: int
    targets: dict[str, str | None] = field(default_factory=dict)


async def preview_screens(
    engine: AsyncEngine, *, now: datetime, views: Sequence[PreviewView], prepare: Prepare | None = None,
    arrange: Arrange | None = None,
) -> dict[str, Screen]:
    """Строит экраны `views` на образцах; ничего не сохраняет. Ключи результата — id из views."""
    for view in views:
        kind, _, step = view.student.partition(":")
        if view.student != ACTIVE and (kind != "new" or step not in NEW_STEPS):
            raise ValueError(f"Неизвестный образец ученика: {view.student}")
    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            # commit внутри сервисов и prepare только освобождает SAVEPOINT: внешняя транзакция не фиксируется.
            async with AsyncSession(
                bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint",
            ) as session:
                if prepare is not None:
                    await prepare(session)
                    await session.commit()
                screens: dict[str, Screen] = {}
                secret = secrets.token_hex(32)
                for student in dict.fromkeys(view.student for view in views):
                    if student == ACTIVE:
                        sample = await _active_sample(session, now)
                    else:
                        sample = await _new_sample(session, now, student.partition(":")[2])
                    await session.flush()
                    session.expunge_all()  # серверные значения (updated_at и т. п.) читаем из базы заново
                    for view in views:
                        if view.student == student:
                            screens[view.id] = await _render(session, sample, view, now, secret, arrange)
                    await session.rollback()
                return screens
        finally:
            await transaction.rollback()


async def _render(session: AsyncSession, sample: _Sample, view: PreviewView, now: datetime, secret: str,
                  arrange: Arrange | None) -> Screen:
    target = view.target
    if target is not None and target.startswith("@"):
        if target not in ("@task", "@setup", "@path", "@topic", "@month"):
            raise ValueError(f"Неизвестный символический target: {target}")
        target = sample.targets.get(target)
    profile = await session.get(UserProfile, sample.user_id, populate_existing=True)
    context = HabitContext(session, profile, now, secret, "preview", view.page, target)
    if arrange is not None:
        await arrange(context, view)
    try:
        return await habit_screen(context)
    except HabitError as exc:
        # Неполный каталог: ученик увидел бы ошибку вместо экрана, предпросмотр показывает её же.
        return Screen(page=view.page, title="Экран недоступен", cards=[Card(text=str(exc))])


# ---------------------------------------------------------------- образец

async def _student(session: AsyncSession, now: datetime, **profile) -> UserProfile:
    # Случайный id: параллельные вызовы не ждут друг друга на уникальном индексе.
    user = TelegramUser(telegram_id=-secrets.randbits(62) - 1, first_name="Образец")
    session.add(user)
    await session.flush()
    row = UserProfile(user_id=user.id, timezone=TIMEZONE, **profile)
    session.add(row)
    session.add(AccessPeriod(
        user_id=user.id, starts_at=now - timedelta(days=30), ends_at=now + timedelta(days=30), days=60, kind="grant",
        request_key=f"preview:{secrets.token_hex(16)}",
    ))
    await session.flush()
    return row


async def _assignment(
    session: AsyncSession, user_id: int, level: Level, *, status: str, at: datetime, **values,
) -> Assignment:
    a = Assignment(
        user_id=user_id, direction_code=level.direction_code, level_id=level.id, status=status,
        already_doing=False, plan_b=False, accelerated=False, starts_program_week=1,
    )
    snap = asg.level_snapshot(level)
    if status != "setup" and (options := snap.pop(VARIANT_OPTIONS, None)):
        snap = {**options[MAIN_VARIANT], "variant_key": MAIN_VARIANT}
    await asg.configure_snapshot(session, a, snap)
    if status != "setup":
        a.setup_step = "done"
        a.target_per_week = a.personal_per_week = snap["target_per_week"]
        days = a.target_per_week if snap["cadence"] == "weekly" else 7
        a.planned_weekdays = sorted({round(i * 7 / days) for i in range(days)})
        a.params = dict(PARAMS)
        a.activated_at = at
    for key, value in values.items():
        setattr(a, key, value)
    session.add(a)
    await session.flush()
    return a


async def _catalog(session: AsyncSession) -> dict[str, list[Level]]:
    """Действующие уровни по направлениям, в порядке направлений."""
    rows = await session.scalars(
        select(Level).join(Direction, Direction.code == Level.direction_code).where(Level.is_active.is_(True))
        .order_by(Direction.position, Level.position).execution_options(populate_existing=True)
    )
    result: dict[str, list[Level]] = {}
    for level in rows:
        result.setdefault(level.direction_code, []).append(level)
    return result


async def _new_sample(session: AsyncSession, now: datetime, step: str) -> _Sample:
    """Ученик посреди первого запуска: всё, что выбирается до шага `step`, уже заполнено."""
    order = ("timezone", "mode", "time", "goal_long", "goal_short", "tasks", "prep", "done")
    passed = order[:order.index(step)]
    profile = await _student(
        session, now,
        onboarding_step="tasks" if step == "prep" else step,
        checklist_mode=schedule.MORNING if "mode" in passed else None,
        checklist_time=CHECKLIST_TIME if "time" in passed else None,
        goal_long=GOALS["goal_long"] if "goal_long" in passed else None,
        goal_short=GOALS["goal_short"] if "goal_short" in passed else None,
    )
    if step in ("prep", "done"):
        first = await asg.first_levels(session)
        # Шаг «Подготовка» — у первого стартового уровня, где она есть; предыдущие уже настроены.
        stop = len(first) if step == "done" else next((i for i, lv in enumerate(first) if lv.prep_step_text), None)
        if stop is not None:
            for level in first[:stop]:
                await _assignment(session, profile.user_id, level, status="active", at=now)
            if step == "prep":
                level = first[stop]
                await _assignment(session, profile.user_id, level, status="setup", at=now, setup_step="prep",
                                  target_per_week=level.target_per_week, params=dict(PARAMS))
    return _Sample(profile.user_id)


async def _active_sample(session: AsyncSession, now: datetime) -> _Sample:
    """Третья неделя, этап 1: есть что показать на каждом экране."""
    today = schedule.local_today(now, TIMEZONE)
    open_date = today - timedelta(days=1)  # утренний режим: сегодня отмечают вчерашний день
    first_date = open_date - timedelta(days=OPEN_DAY - 1)
    mode = schedule.MORNING
    started = schedule.slot_for(first_date, mode, CHECKLIST_TIME, TIMEZONE) - timedelta(days=1)
    profile = await _student(
        session, now, checklist_mode=mode, checklist_time=CHECKLIST_TIME, onboarding_step="done",
        onboarding_completed_at=started, program_start_date=first_date, **GOALS,
    )
    uid = profile.user_id
    catalog = await _catalog(session)

    active: list[tuple[Assignment, Level]] = []
    pending = None
    for code, levels in catalog.items():
        current, checkpoint = levels[0], None
        if code == "nutrition":
            # Дневник питания открывается своим уровнем: образец дошёл до него, предыдущие пройдены.
            index = next((i for i, lv in enumerate(levels) if lv.key == food_journal.LEVEL_KEY), 0)
            current = levels[index]
            for level in levels[:index]:
                await _assignment(session, uid, level, status="closed", at=started, closed_at=started,
                                  checkpoint_week=1, ended_week=1, close_reason="replaced")
        elif code == "sleep" and len(levels) > 1:
            checkpoint = 2
        a = await _assignment(session, uid, current, status="active", at=started, checkpoint_week=checkpoint)
        active.append((a, current))
        if checkpoint:
            pending = await _assignment(session, uid, levels[1], status="setup", at=now)

    await _history(session, profile, [a for a, _ in active], first_date, now)
    for a, level in active:
        for week in (1, 2, 3):
            closed = week < 3
            opened = schedule.slot_for(first_date + timedelta(days=7 * (week - 1)), mode, CHECKLIST_TIME, TIMEZONE)
            count = asg.week_target(a)
            session.add(DirectionWeek(
                user_id=uid, program_week=week, direction_code=a.direction_code, assignment_id=a.id,
                level_key=level.key, level_position=level.position, per_week=count, target=count, opened_at=opened,
                done=count if closed else None, success=True if closed else None,
                at_target=True if closed else None, closed_at=opened + timedelta(days=8) if closed else None,
                streak=(week if a.checkpoint_week else week - 1) if closed else None,
            ))

    points = 340
    session.add(UserRewards(
        user_id=uid, points=points, spent_points=0, streak=8, best_streak=11, freezes=1,
        settled_day_index=OPEN_DAY - 1, status_key=status_for_points(points),
    ))
    for key in ("first_step", "streak_7"):
        session.add(UserAchievement(
            user_id=uid, achievement_key=key, unlocked_at=now - timedelta(days=7),
            source_key=f"preview:{uid}:{key}", context="preview",
        ))
    await _diary(session, uid, today, now)
    topic, materials = await _materials(session, uid, [level.id for _, level in active], now)

    # «О задании» — там, где больше материалов и есть подготовительный шаг.
    shown = max(
        (a for a, _ in active),
        key=lambda a: (materials.get(a.level_id, 0), bool(a.level_snapshot.get("prep_step_text"))), default=None,
    )
    return _Sample(uid, {
        "@task": f"card:{shown.id}" if shown else None,
        "@setup": setup_target(pending.id) if pending else None,
        "@path": pending.direction_code if pending else next(iter(catalog), None),
        "@topic": f"{topic}:0",
        "@month": f"month:{today.year:04d}-{today.month:02d}",
    })


async def _history(session, profile: UserProfile, active: list[Assignment], first_date, now: datetime) -> None:
    """Шестнадцать закрытых дней и открытый, отмеченный частично."""
    mode = profile.checklist_mode
    days = []
    for index in range(1, OPEN_DAY + 1):
        report = first_date + timedelta(days=index - 1)
        slot = schedule.slot_for(report, mode, CHECKLIST_TIME, TIMEZONE)
        deadline = schedule.deadline_for(report, mode, TIMEZONE)
        lines = [
            line for a in active
            if (line := compose_line(a, report_date=report, mode=mode, done=0, postponed_here=set()))
        ]
        answered = []
        for number, line in enumerate(lines):
            if index == OPEN_DAY:
                answer = "done" if number == 0 else None
            elif index == FROZEN_DAY:
                answer = "missed"
            elif line["kind"] == "weekly_offplan":
                answer = "done" if index % 3 == 0 else None
            elif (index + number) % 5 == 0:
                answer = "failed" if line["kind"] == "weekly_planned" else "not_today"
            else:
                answer = "done"
            answered.append({
                **line, "position": number, "answer": answer,
                "answered_at": None if answer is None else min(slot + timedelta(minutes=10), now),
                "answered_by": None if answer is None else "system" if answer == "missed" else "user",
            })
        completed = index != FROZEN_DAY and all(row["answer"] for row in answered if row["required"])
        closed = index < OPEN_DAY
        checklist = Checklist(
            user_id=profile.user_id, report_date=report, mode=mode, timezone=TIMEZONE, scheduled_for=slot,
            # Открытый день не должен закрыться из-за часа, в который смотрят предпросмотр.
            deadline_at=deadline if closed else max(deadline, now + timedelta(hours=1)),
            program_day_index=index, program_week=(index - 1) // 7 + 1, week_day=(index - 1) % 7 + 1,
            delivery_state="sent", sent_at=slot, chat_id=0,
            completed_at=slot + timedelta(hours=1) if completed else None,
            closed_at=deadline if closed else None,
        )
        session.add(checklist)
        days.append((checklist, answered))
    await session.flush()
    for checklist, answered in days:
        session.add_all(ChecklistLine(checklist_id=checklist.id, **row) for row in answered)
    frozen = days[FROZEN_DAY - 1][0]
    session.add(StreakDay(
        user_id=profile.user_id, checklist_id=frozen.id, program_day_index=FROZEN_DAY,
        report_date=frozen.report_date, status="frozen", streak_after=FROZEN_DAY - 1, freezes_after=0,
    ))


async def _diary(session: AsyncSession, user_id: int, today, now: datetime) -> None:
    """Две записи без фото: кадру предпросмотра нечего загружать."""
    entries = (("breakfast", "Овсянка с ягодами и творог", 2), ("lunch", "Курица, гречка и салат из овощей", 1))
    for number, (meal, body, hours) in enumerate(entries, 1):
        session.add(FoodJournalEntry(
            user_id=user_id, message_id=number, report_date=today, eaten_at=now - timedelta(hours=hours),
            meal=meal, photo_ids=[], photo_message_ids=[], body=body,
        ))


async def _materials(session: AsyncSession, user_id: int, level_ids: list[int], now: datetime):
    """Отмечает часть материалов изученными. Возвращает самую полную тему и число материалов по уровням."""
    items = (await session.scalars(
        select(ContentItem).where(ContentItem.level_id.in_(level_ids) | ContentItem.level_id.is_(None))
        .order_by(ContentItem.position, ContentItem.id)
    )).all()
    by_level: dict[int, int] = {}
    by_topic = {"nutrition": [], "sleep": [], "activity": []}
    studied = []
    for item in items:
        if item.level_id is not None:
            if item.role in content.ROLES:
                if not by_level.get(item.level_id) and content.item_ready(item):
                    studied.append(item.id)
                by_level[item.level_id] = by_level.get(item.level_id, 0) + 1
        elif item.topic in by_topic and item.role in ("library", "onboarding"):
            by_topic[item.topic].append(item)
    for rows in by_topic.values():
        studied.extend(item.id for item in [row for row in rows if content.item_ready(row)][:2])
    session.add_all(
        ContentProgress(user_id=user_id, content_item_id=item_id, studied_at=now - timedelta(days=1))
        for item_id in studied
    )
    return max(by_topic, key=lambda code: len(by_topic[code])), by_level
