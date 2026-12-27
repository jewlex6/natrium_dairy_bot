"""Экраны Mini App на данных программы привычек."""

import html
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from functools import partial
from html.parser import HTMLParser
from urllib.parse import urlsplit

from sqlalchemy import select

from natrium.models import Assignment, Checklist, ContentItem, Direction, Level
from natrium.services import (
    assignments, checklists, content, content_progress, early_checklist, food_journal, library, path, progression,
    rewards, schedule, stats, survey,
)
from natrium.services.access import get_access_status
from natrium.services.app_texts import DEFAULT_LABELS, Labels, load_labels
from natrium.services.habit_actions import (
    Action, Calendar, CalendarDay, Card, ChallengeRow, ChallengesView, ChecklistRow, ChecklistView, DiaryDayView, DiaryEmptyView,
    DiaryEntryView, DiaryLockedView, DonutItem, DonutsView,
    ExplainView, FilterItem, FilterView, FreezePurchaseView, HabitContext, HabitError, HeadingView, HeroDay, HeroDirection, HeroShelf,
    HeroStreak, HeroTask, HeroTitle, LadderLevel, LadderView, LevelsRowGeneral, LevelsRowItem, LevelsRowView, MaterialView, MedalView,
    Metric, NextChecklistView, Page, PagerView, PlatesRow, PlatesView, PointsStep, PointsView, PrepView, Progress,
    RopeView, STALE, Screen, SectionsView, TaskView, TaskWhatView, TimeWindow, TopicView, TransitionView,
    WhyView,
)
from natrium.services.habit_setup import (
    assignment_version, onboarding_screen, settings_screen, setup_cards, setup_target,
)
from natrium.services.progression_rules import stage_of, stage_title
from natrium.services.rewards_rules import FREEZE_PRICE, MAX_FREEZES, POINTS, STATUSES
from natrium.services.texts import format_date, format_report_date, load_texts, text

TOPICS = {"nutrition": "Питание", "sleep": "Сон", "activity": "Активность", "habits": "Привычки"}
CHECKLIST_ANSWERS = {
    "done": "Сделано", "not_today": "Не сегодня", "postponed": "Перенесено",
    "failed": "Не получилось", "missed": "Пропущено",
}
EARLY_NOTES = {"requested": "app.home.send_requested", "used": "app.home.send_used", "open": "app.home.send_open"}
NOT_READY = {"telegram_post": "app.task.not_ready_post", "video": "app.task.not_ready_video"}
MATERIAL_ROLES = {"why": "Зачем", "how": "Как", "deep": "Глубже"}
WEEKDAYS = ("ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС")
DAY_LABELS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
CHECKLIST_STATES = {"done", "not_today", "postponed", "failed", "missed"}
TOPIC_EMOJI = {"habits": "🧠"}
CALENDAR_LABELS = {
    stats.CAL_PERFECT: "Всё выполнено",
    stats.CAL_PART: "Выполнена часть заданий",
    stats.CAL_FILLED: "Заполнено без выполнений",
    stats.CAL_EMPTY: "Не отмечено",
    stats.CAL_FROZEN: "Заморозка",
    stats.CAL_OPEN: "День открыт",
    stats.CAL_NONE: "Нет чек-листа",
}


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "br":
            self.parts.append("\n")


def plain_markup(body: str) -> str:
    """Текст из шаблона бота, который хранится с Telegram HTML-разметкой."""
    parser = _PlainText()
    parser.feed(body)
    parser.close()
    return "".join(parser.parts)


def metric(label: str, value: object) -> Metric:
    return Metric(label=label, value=str(value))


def navigation(label: str, page: Page, target: str | None = None) -> Action:
    return Action(label=label, page=page, target=target)


def missing() -> HabitError:
    return HabitError("Раздел не найден", 404)


def relative_text(delta: timedelta, t: Labels = DEFAULT_LABELS) -> str | None:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 0:
        return None
    if minutes == 0:
        return t("app.home.now")
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    parts = [f"{days} дн."] if days else []
    if hours:
        parts.append(f"{hours} ч")
    if mins and not days:
        parts.append(f"{mins} мин")
    return t("app.home.in_time", time=" ".join(parts))


def heading(label: str) -> Card:
    return Card(title=label, view=HeadingView(text=label))


async def send_early(ctx: HabitContext, report_date: date, _value: str | None) -> None:
    if not await early_checklist.request(ctx.session, ctx.user_id, report_date=report_date, now=ctx.now):
        raise HabitError(STALE, 409)
    ctx.notice = ctx.t("app.home.send_notice")


async def next_slot(ctx: HabitContext) -> Card:
    plan = await checklists.next_checklist_plan(ctx.session, ctx.user_id, now=ctx.now)
    status = await get_access_status(ctx.session, ctx.user_id, now=ctx.now)
    if plan is None or not status.is_active or (status.ends_at is not None and plan.slot >= status.ends_at):
        return Card(title=ctx.t("app.home.next_title"), text=ctx.t("app.home.next_none"))
    when = plan.slot.astimezone(schedule.zone(ctx.profile.timezone))
    early = await early_checklist.availability(ctx.session, ctx.user_id, now=ctx.now)
    send = None
    note = ctx.t(EARLY_NOTES[early.reason]) if early.reason in EARLY_NOTES else None
    if early.reason is None:
        send = ctx.button(
            ctx.t("app.home.send_now"), f"early:{early.report_date.isoformat()}",
            partial(send_early, ctx, early.report_date),
        )
        if early.closes_current:
            note = ctx.t("app.home.send_closes")
    return Card(
        title=ctx.t("app.home.next_title"),
        text=f"{format_date(plan.slot, ctx.profile.timezone)}, {schedule.format_time(when.time())}\n"
             f"За {format_report_date(plan.report_date)}. Чек-лист придёт в Telegram.",
        view=NextChecklistView(
            when=format_report_date(when.date()), time=when.strftime("%H:%M"),
            relative=relative_text(plan.slot - ctx.now, ctx.t), send=send, note=note,
        ),
    )


def stage_label(week: int, t: Labels) -> str:
    if week > 18:
        return t("app.home.stage_done")
    stage = stage_of(week)
    return f"{stage} «{stage_title(stage)}»"


async def buy_freeze(
    ctx: HabitContext, key: str, points: int, freezes: int, _value: str | None,
) -> None:
    if not await rewards.purchase_freeze(
        ctx.session, ctx.user_id, key=key, now=ctx.now, expected_points=points, expected_freezes=freezes,
    ):
        raise HabitError(STALE, 409)
    ctx.notice = ctx.t("app.stats.freeze_bought")


def freeze_offer(ctx: HabitContext, info: stats.UserStats) -> FreezePurchaseView:
    """Предложение купить заморозку: блок «Заморозки» в статистике."""
    missing_points = max(FREEZE_PRICE - info.available_points, 0)
    action = None
    if info.freezes < MAX_FREEZES and not missing_points:
        key = f"freeze:{FREEZE_PRICE}:{info.freezes}:{info.available_points}"
        # Расходы растут с каждой покупкой: ключ не повторится, даже если баланс и запас вернулись к прежним.
        spent = info.points - info.available_points
        ledger_key = f"{key}:{spent}:{ctx.user_id}:{ctx.profile.updated_at.isoformat()}"
        action = ctx.button(
            f"Купить за {FREEZE_PRICE} очков", key,
            partial(buy_freeze, ctx, ledger_key, info.available_points, info.freezes),
        )
    return FreezePurchaseView(
        freezes=info.freezes, capacity=MAX_FREEZES, price=FREEZE_PRICE,
        available_points=info.available_points, missing_points=missing_points, buy=action,
    )


async def mark_challenge(ctx: HabitContext, week: int, direction: str, _value: str | None) -> None:
    result = await progression.complete_challenge(ctx.session, ctx.user_id, week, direction, ctx.now)
    if result.status == "unavailable":
        raise HabitError(STALE, 409)
    ctx.notice = ctx.t("app.home.challenge_notice")
    ctx.redraw_ids.extend(await ctx.session.scalars(select(Checklist.id).where(
        Checklist.user_id == ctx.user_id, Checklist.program_week == week, Checklist.closed_at.is_(None))))


async def challenges_card(ctx: HabitContext) -> Card | None:
    """Мини-челленджи текущей недели одной карточкой; до первой недели её нет."""
    challenges = await progression.current_challenges(ctx.session, ctx.user_id)
    if not challenges:
        return None
    week = challenges[0].week
    rows, lines, actions = [], [], []
    for c in challenges:
        row = ChallengeRow(code=c.direction, emoji=c.emoji, title=c.title, completed=c.completed)
        if c.text is None:
            lines.append(f"{c.emoji} {c.title} · {ctx.t('app.home.challenge_none')}")
        else:
            row.text, row.points = c.text, c.points
            status = ctx.t("app.home.challenge_done") if c.completed else ctx.t(
                "app.home.challenge_points", points=c.points)
            lines.append(f"{c.emoji} {c.title} · {status}\n{c.text}")
            if not c.completed:
                row.mark = ctx.button(
                    ctx.t("app.home.challenge_mark"), f"challenge:{week}:{c.direction}",
                    partial(mark_challenge, ctx, week, c.direction))
                # В запасном виде карточки кнопки идут списком: без названия направления их не различить.
                actions.append(row.mark.model_copy(update={"label": f"{row.mark.label}: {c.emoji} {c.title}"}))
        rows.append(row)
    return Card(
        title=ctx.t("app.home.challenge_label_week", week=week), text="\n".join(lines),
        actions=actions or None, view=ChallengesView(week=week, rows=rows),
    )


async def home_screen(ctx: HabitContext) -> Screen:
    week = await stats.display_week(ctx.session, ctx.user_id)
    overview = await rewards.rewards_overview(ctx.session, ctx.user_id)
    today = schedule.local_today(ctx.now, ctx.profile.timezone)
    strip = await stats.week_strip(ctx.session, ctx.user_id, today)
    hero = HeroStreak(
        week=week, stage=stage_label(week, ctx.t), streak=overview.streak, points=overview.available_points,
        status=overview.status_title,
        days=[HeroDay(label=DAY_LABELS[day.weekday()], state=state) for day, state in strip],
    )
    cards = []
    if question := await survey.home_card(ctx, plain_markup):
        cards.append(question)
    for checklist in await checklists.open_checklists(ctx.session, ctx.user_id, now=ctx.now):
        snap = await checklists.load_snapshot(ctx.session, checklist.id, now=ctx.now)
        if snap is None or snap.closed:
            continue
        cards.append(Card(
            title=f"Чек-лист · {format_report_date(snap.report_date)}",
            text="\n".join(
                f"{line.emoji} {html.unescape(line.text)} · {CHECKLIST_ANSWERS.get(line.answer, 'Ждёт ответа')}"
                + (f"\n{line.diary_prompt}" if line.diary_prompt and line.answer is None else "")
                for line in snap.lines
            ) + "\nОтветить можно в Telegram.",
            view=ChecklistView(
                date=f"{WEEKDAYS[snap.report_date.weekday()]} · {snap.report_date:%d.%m}",
                rows=[ChecklistRow(
                    emoji=line.emoji, text=html.unescape(line.text) + ("\n" + line.diary_prompt if line.diary_prompt and line.answer is None else ""),
                    hint=ctx.t(
                        "app.home.week_hint", done=line.week_done, target=line.week_target,
                    ) if line.week_target else None,
                    state=line.answer if line.answer in CHECKLIST_STATES else "wait",
                ) for line in snap.lines],
            ),
        ))
    if card := await challenges_card(ctx):
        cards.append(card)
    cards.append(await next_slot(ctx))
    links = [
        navigation(ctx.t("app.tasks.title"), "tasks"), navigation(ctx.t("app.nav.settings"), "settings"),
        navigation(ctx.t("app.nav.stats"), "stats"), navigation(ctx.t("app.nav.path"), "path"),
        navigation(ctx.t("app.nav.achievements"), "achievements"), navigation(ctx.t("app.nav.library"), "library"),
        navigation(ctx.t("app.nav.diary_full"), "diary"),
    ]
    cards.append(Card(actions=links, view=SectionsView(links=links)))
    return Screen(
        page="home", title="Натриум", subtitle=f"Неделя {week} · Этап {stage_label(week, ctx.t)}", hero=hero, cards=cards,
    )


def diary_day_target(value: str | None, today: date) -> date:
    if value is None:
        return today
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            day = date.fromisoformat(value)
        except ValueError:
            raise missing() from None
        if day <= today:
            return day
    raise missing()


async def diary_screen(ctx: HabitContext) -> Screen:
    access = await food_journal.get_access(ctx.session, ctx.user_id, ctx.now)
    title = ctx.t("app.nav.diary_full")
    if not access.is_open:
        reason = "\n\n".join(access.locked_reason(t=ctx.t))
        path_link = navigation(ctx.t("app.diary.open_path"), "path", "nutrition")
        card = Card(title=ctx.t("app.diary.locked"), text=reason, actions=[path_link], view=DiaryLockedView(
            level=access.level, current=access.current, total=access.total, title=ctx.t("app.diary.locked"),
            text="\n\n".join(access.locked_reason(numbered=False, t=ctx.t)), open=path_link,
        ))
        hero = HeroTitle(title=title, text=ctx.t("app.diary.locked_lead"))
        return Screen(page="diary", title=title, hero=hero, cards=[card])
    today = schedule.local_today(ctx.now, access.timezone)
    day = diary_day_target(ctx.target, today)
    entries = await food_journal.day_entries(ctx.session, ctx.user_id, day)
    previous, following = await food_journal.neighbor_days(ctx.session, ctx.user_id, day, today)

    def day_link(value: date | None) -> Action | None:
        return None if value is None else navigation(food_journal.short_date(value), "diary", value.isoformat())

    label, shown = food_journal.day_label(day, today, ctx.t), food_journal.short_date(day)
    links = [link for link in (day_link(previous), day_link(following)) if link]
    cards = [Card(title=label, text=shown, actions=links or None, view=DiaryDayView(
        label=label, date=shown, prev=day_link(previous), next=day_link(following),
    ))]
    for entry in entries:
        emoji, meal = food_journal.meal_info(entry.meal)
        at = food_journal.entry_time(entry, access.timezone)
        cards.append(Card(title=f"{emoji} {meal} · {at}", text=entry.body or "Без подписи", view=DiaryEntryView(
            emoji=emoji, meal=meal, time=at, text=entry.body,
            photos=[f"/api/diary/photo/{entry.message_id}/{index}" for index in range(len(entry.photo_ids))],
            unset=True if entry.meal is None else None,
        )))
    if not entries:
        empty = (
            (ctx.t("app.diary.empty_today_title"), ctx.t("app.diary.empty_today_text"))
            if day == today else (ctx.t("app.diary.empty_day_title"), ctx.t("app.diary.empty_day_text"))
        )
        cards.append(Card(title=empty[0], text=empty[1], view=DiaryEmptyView(title=empty[0], text=empty[1])))
    count = ctx.t.plural("app.diary.count", len(entries)) if entries else ctx.t("app.diary.count_none")
    return Screen(
        page="diary", title=title,
        hero=HeroTitle(title=title, text=f"{ctx.t('app.diary.today') if day == today else shown} · {count}"), cards=cards,
    )


async def complete_preparation(ctx: HabitContext, assignment_id: int, _value: str | None) -> None:
    await rewards.get_rewards(ctx.session, ctx.user_id)
    result = await assignments.complete_prep_later(ctx.session, ctx.user_id, assignment_id, ctx.now)
    if result != "ok":
        raise HabitError(STALE, 409)
    ctx.notice = ctx.t("app.task.prep_notice")


async def study_material(ctx: HabitContext, content_item_id: int, _value: str | None) -> None:
    try:
        await content_progress.mark_studied(ctx.session, ctx.user_id, content_item_id, ctx.now)
    except content_progress.NotStudiable:
        raise HabitError(STALE, 409) from None


async def tasks_screen(ctx: HabitContext) -> Screen:
    session, uid = ctx.session, ctx.user_id
    pending = await progression.pending_setup_assignments(session, uid)
    if ctx.target and ctx.target.startswith("setup:"):
        a = next((row for row in pending if setup_target(row.id) == ctx.target), None)
        if a is not None:
            direction = await session.get(Direction, a.direction_code)
            cards = await setup_cards(ctx, a, direction)
        else:
            match = re.fullmatch(r"setup:([1-9][0-9]{0,18})", ctx.target)
            if match is None or int(match[1]) >= 2**63:
                raise missing()
            a = await session.scalar(select(Assignment).where(
                Assignment.id == int(match[1]), Assignment.user_id == uid,
                Assignment.status.in_(("active", "scheduled")),
            ))
            if a is None:
                raise missing()
            start = (
                ctx.t("app.setup.already") if a.status == "active"
                else ctx.t("app.setup.starts_week", week=a.starts_program_week)
            )
            cards = [Card(title=a.level_snapshot["title"], text=start)]
        title = ctx.t("app.setup.title")
        return Screen(page="tasks", title=title, hero=HeroTitle(title=title), cards=cards)

    if ctx.target and ctx.target.startswith("card:"):
        active = await assignments.active_assignments(session, uid)
        a = next((row for row in active if f"card:{row.id}" == ctx.target), None)
        if a is None:
            raise missing()
        return await assignment_screen(ctx, a, "tasks")

    if ctx.target is not None:
        raise missing()
    week = await stats.display_week(session, uid)
    infos = await path.level_infos(session)
    directions = {d.code: d for d in await session.scalars(select(Direction))}

    def level_of(a: Assignment) -> int:
        info = infos.get(a.level_id)
        return info.position if info else 1

    tasks: list[Card] = []
    for a in pending:
        direction = directions[a.direction_code]
        setup = navigation(ctx.t("app.tasks.setup_button"), "tasks", setup_target(a.id))
        tasks.append(Card(
            title=f"{direction.emoji} {a.level_snapshot['title']}",
            text="Следующий уровень ждёт настройки",
            actions=[setup],
            view=TaskView(
                emoji=direction.emoji, direction=direction.title, title=a.level_snapshot["title"], level=level_of(a),
                difficulty=path.snapshot_difficulty(a, infos), is_new=True, primary=setup,
                text=ctx.t("app.tasks.next_waiting"),
            ),
        ))
    scheduled = await session.scalars(
        select(Assignment).join(Direction, Direction.code == Assignment.direction_code)
        .where(Assignment.user_id == uid, Assignment.status == "scheduled").order_by(Direction.position)
    )
    for a in scheduled:
        direction = directions[a.direction_code]
        tasks.append(Card(
            title=f"{direction.emoji} {a.level_snapshot['title']}",
            text=f"Задание начнётся с недели {a.starts_program_week}",
            view=TaskView(
                emoji=direction.emoji, direction=direction.title, title=a.level_snapshot["title"], level=level_of(a),
                difficulty=path.snapshot_difficulty(a, infos), scheduled=ctx.t("app.tasks.scheduled", week=a.starts_program_week),
            ),
        ))
    checkpoint = {item.direction: item for item in await rewards.checkpoint_progress(session, uid)}
    for item in await path.current_week_progress(session, uid, week):
        a, basis = item.assignment, item.basis
        if a.status != "active":
            continue
        direction = directions[a.direction_code]
        cp = checkpoint.get(a.direction_code)
        tasks.append(build_task_card(
            direction=direction, assignment=a, basis=basis, level_position=level_of(a),
            difficulty=path.snapshot_difficulty(a, infos), credited=item.credited,
            workout_text=item.workout_progress(ctx.t), checkpoint_weeks=cp.weeks_left if cp else None, t=ctx.t,
        ))
    cards: list[Card] = []
    if card := await challenges_card(ctx):
        cards.append(card)
    diary_assignments = (await session.scalars(select(Assignment).where(
        Assignment.user_id == uid,
        Assignment.level_snapshot["key"].astext == food_journal.LEVEL_KEY,
        Assignment.status.in_(("active", "closed", "deferred")),
    ))).all()
    nutrition = next((dp for dp in await path.direction_paths(session, uid) if dp.code == "nutrition"), None)
    if any(a.checkpoint_week is not None for a in diary_assignments) or (nutrition and nutrition.maintenance):
        cards.append(Card(title=ctx.t("app.tasks.rule_title"), text=ctx.t("app.tasks.rule_text")))
    return build_tasks_screen(week, cards, tasks, ctx.t)


def build_task_card(
    *, direction: Direction, assignment: Assignment, basis: path.AssignmentBasis, level_position: int,
    difficulty: int, credited: int, workout_text: str, checkpoint_weeks: int | None, t: Labels = DEFAULT_LABELS,
) -> Card:
    """Карточка действующего задания в «Моих заданиях». Без базы: её же рисует предпросмотр редактора."""
    details = "\n".join(filter(None, (
        basis.report_text if basis.typed else basis.plan_b_task or basis.task, workout_text,
    )))
    metrics = [
        metric("Зачтено за неделю", f"{credited} / {basis.per_week}"),
        metric("Полная цель в неделю", basis.target),
    ]
    weeks_left = checkpoint_weeks if checkpoint_weeks and checkpoint_weeks > 0 else None
    if weeks_left:
        metrics.append(metric("Недель до чек-пойнта", weeks_left))
    about = navigation(t("app.tasks.about"), "tasks", f"card:{assignment.id}")
    return Card(
        title=f"{direction.emoji} {basis.title}", text=details, metrics=metrics,
        actions=[about],
        view=TaskView(
            emoji=direction.emoji, direction=direction.title, title=basis.title, level=level_position,
            difficulty=difficulty, text=details, week_done=credited, week_total=basis.per_week,
            goal=t("app.tasks.goal", target=basis.target), checkpoint_weeks=weeks_left, about=about,
        ),
    )


def build_tasks_screen(week: int, cards: list[Card], tasks: list[Card], t: Labels = DEFAULT_LABELS) -> Screen:
    cards = list(cards)
    if tasks:
        cards.extend([heading(t("app.tasks.main_heading")), *tasks])
    if not cards:
        cards.append(Card(text=t("app.tasks.empty")))
    return Screen(
        page="tasks", title=t("app.tasks.title"), subtitle=t("app.tasks.week", week=week),
        hero=HeroTitle(title=t("app.tasks.title"), text=t("app.tasks.week", week=week)), cards=cards,
    )


def month_target(year: int, month: int) -> str:
    return f"month:{year:04d}-{month:02d}"


def ratio(numerator: int, denominator: int, percent: int) -> str:
    return f"{percent}% · {numerator} / {denominator}" if denominator else "—"


async def stats_screen(ctx: HabitContext) -> Screen:
    if ctx.target is not None:
        match = re.fullmatch(r"month:([0-9]{4})-(0[1-9]|1[0-2])", ctx.target)
        if match is None or not int(match[1]):
            raise missing()
        month = await stats.month_calendar(ctx.session, ctx.user_id, int(match[1]), int(match[2]), ctx.now)
        actions = []
        if month.prev_month:
            actions.append(navigation(ctx.t("app.stats.prev_month"), "stats", month_target(*month.prev_month)))
        if month.next_month:
            actions.append(navigation(ctx.t("app.stats.next_month"), "stats", month_target(*month.next_month)))
        actions.append(navigation(ctx.t("app.stats.to_stats"), "stats"))
        cards = [Card(
            title=month.title,
            calendar=Calendar(weeks=[
                [
                    CalendarDay(day=cell.day.day, symbol=cell.symbol, label="Не учтён из-за сбоя" if cell.excused else CALENDAR_LABELS[cell.symbol])
                    if cell.day is not None else None
                    for cell in week
                ]
                for week in month.weeks
            ]),
            actions=actions,
        ), Card(title=ctx.t("app.stats.legend_title"), text=plain_markup(await text(ctx.session, "stats.legend")))]
        title = ctx.t("app.stats.calendar")
        return Screen(page="stats", title=title, hero=HeroTitle(title=title), cards=cards)

    info = await stats.user_stats(ctx.session, ctx.user_id, ctx.now)
    today = schedule.local_today(ctx.now, ctx.profile.timezone)
    calendar_link = navigation(ctx.t("app.stats.calendar"), "stats", month_target(today.year, today.month))
    titles = await load_texts(ctx.session, [f"status.{key}" for key, _ in STATUSES])
    next_hint = None
    if info.next_status_title and info.points_to_next is not None:
        next_hint = ctx.t("app.stats.next_status", status=info.next_status_title, points=info.points_to_next)
    cards = [Card(
        title="Прогресс", metrics=[
            metric("Очки", info.points), metric("Статус", info.status_title), metric("Серия", info.streak),
            metric("Лучшая серия", info.best_streak), metric("Заморозки", info.freezes),
        ], actions=[calendar_link],
        view=PointsView(
            points=info.points, status=info.status_title,
            ladder=[PointsStep(title=titles[f"status.{key}"], from_=threshold) for key, threshold in STATUSES],
            next_hint=next_hint, streak=info.streak, best=info.best_streak, freezes=info.freezes,
            freeze=freeze_offer(ctx, info),
            calendar=calendar_link,
        ),
    )]
    for window in info.windows:
        card = Card(title=ctx.t("app.stats.window", size=window.size), metrics=[
            metric(ctx.t("app.stats.filling"), ratio(window.filled_days, window.valid_days, window.fill_percent)),
            *(metric(d.title, ratio(d.done, d.opportunities, d.percent)) for d in window.directions),
        ])
        if window is info.w7:
            card.view = PlatesView(
                title=ctx.t(
                    "app.stats.plates_title", size=window.size, filled=window.filled_days, total=window.valid_days,
                ),
                text=ctx.t("app.stats.plates_text"),
                rows=[
                    PlatesRow(emoji=d.emoji, title=d.title, done=d.done, total=d.opportunities)
                    for d in window.directions
                ],
            )
        elif window is info.w28:
            card.view = DonutsView(
                title=ctx.t("app.stats.donuts_title", size=window.size), text=ctx.t("app.stats.donuts_text"),
                items=[
                    DonutItem(label=ctx.t("app.stats.filling"), percent=window.fill_percent),
                    *(DonutItem(label=d.title, percent=d.percent) for d in window.directions),
                ],
            )
        cards.append(card)
    explanation = "\n\n".join(ctx.t(f"app.stats.how_{name}") for name in ("window", "done", "credit"))
    how = ctx.t("app.stats.how_title")
    cards.append(Card(title=how, text=explanation, view=ExplainView(title=how, text=explanation)))
    return Screen(
        page="stats", title=ctx.t("app.nav.stats"),
        hero=HeroTitle(title=ctx.t("app.nav.stats"), text=ctx.t("app.stats.lead")),
        cards=cards,
    )


async def path_screen(ctx: HabitContext) -> Screen:
    directions = await path.direction_paths(ctx.session, ctx.user_id)
    if ctx.target is None:
        current = sum(d.done_count for d in directions)
        total = sum(d.total for d in directions)
        cards = []
        for d in directions:
            open_levels = navigation("Уровни", "path", d.code)
            now_level = None if d.maintenance else next(
                (lv.title for lv in d.levels if lv.position == d.current_position), None,
            )
            cards.append(Card(
                title=f"{d.emoji} {d.title}",
                metrics=[metric("Пройдено уровней", f"{d.done_count} / {d.total}")],
                text="Поддержание" if d.maintenance else None,
                actions=[open_levels],
                view=RopeView(
                    emoji=d.emoji, title=d.title, done=d.done_count, total=d.total, current=now_level,
                    maintenance=d.maintenance, open=open_levels,
                ),
            ))
        return Screen(
            page="path", title=ctx.t("app.nav.path"), progress=Progress(current=current, total=total),
            hero=HeroTitle(title=ctx.t("app.nav.path"), text=ctx.t("app.path.lead")),
            cards=cards,
        )
    chosen = next((d for d in directions if d.code == ctx.target), None)
    if chosen is None:
        raise missing()
    return build_direction_screen(chosen, ctx.t)


def build_direction_screen(chosen: path.DirectionPath, t: Labels = DEFAULT_LABELS) -> Screen:
    """Лестница уровней направления. Без базы: её же рисует предпросмотр редактора."""
    states = {state: t(f"app.path.state_{state}") for state in ("current", "done", "pending", "scheduled")}
    notes = {**states, "locked": t("app.path.state_later")}
    states["locked"] = "Закрыт"  # только в запасном тексте карточки
    ladder = []
    setups = []
    for level in chosen.levels:
        action = (
            navigation(t("app.tasks.setup_button"), "tasks", setup_target(level.assignment_id))
            if level.state == "pending" and level.assignment_id is not None else None
        )
        if action:
            setups.append(action)
        ladder.append(LadderLevel(
            level=level.position, title=level.title, difficulty=level.difficulty, state=level.state,
            note=notes[level.state], action=action,
        ))
    transition = "\n\n".join((t("app.path.rule_normal"), t("app.path.rule_reduced")))
    cards = [
        Card(
            title="Уровни",
            text="\n".join(f"{lv.position}. {lv.title} · {states[lv.state]}" for lv in chosen.levels),
            actions=setups or None, view=LadderView(levels=ladder),
        ),
        Card(
            title="Переход между уровнями", text=transition,
            view=TransitionView(
                steps=[t(f"app.path.step_{step}") for step in ("one", "two", "up")], text=transition,
            ),
        ),
    ]
    return Screen(
        page="path", title=f"{chosen.emoji} {chosen.title}",
        hero=HeroDirection(
            emoji=chosen.emoji, title=chosen.title, text=chosen.description or "", done=chosen.done_count,
            total=chosen.total,
        ),
        cards=cards,
    )


async def achievements_screen(ctx: HabitContext) -> Screen:
    overview = await rewards.rewards_overview(ctx.session, ctx.user_id)
    achievements = await rewards.list_achievements(ctx.session, ctx.user_id)
    count = sum(a.unlocked_at is not None for a in achievements)
    metrics = [
        metric(ctx.t("app.ach.status"), overview.status_title), metric(ctx.t("app.ach.points"), overview.points),
    ]
    if overview.next_status_title and overview.next_status_points is not None:
        metrics.append(metric(
            ctx.t("app.ach.to_status", status=overview.next_status_title),
            overview.next_status_points - overview.points,
        ))

    def medal(a) -> Card:
        title = plain_markup(a.title)
        condition = plain_markup(a.condition)
        unlocked = format_date(a.unlocked_at, ctx.profile.timezone) if a.unlocked_at else None
        return Card(
            title=f"{a.icon} {title}", text=condition,
            metrics=[metric("Открыто", unlocked)] if unlocked else [metric("Статус", "Ещё не открыто")],
            view=MedalView(icon=a.icon, title=title, condition=condition, unlocked=unlocked),
        )

    opened = [medal(a) for a in achievements if a.unlocked_at is not None]
    ahead = [medal(a) for a in achievements if a.unlocked_at is None]
    cards = [Card(metrics=metrics)]
    if opened:
        cards.extend([heading(ctx.t("app.ach.opened")), *opened])
    if ahead:
        cards.extend([heading(ctx.t("app.ach.ahead")), *ahead])
    return Screen(
        page="achievements", title=ctx.t("app.nav.achievements"),
        progress=Progress(current=count, total=len(achievements)),
        hero=HeroTitle(
            title=ctx.t("app.nav.achievements"), text=ctx.t("app.ach.lead", count=count, total=len(achievements)),
        ),
        cards=cards,
    )


def material_source(item: ContentItem, t: Labels = DEFAULT_LABELS) -> tuple[str, str | None]:
    """Заголовок и источник («YouTube · Спорт и торт · выпуск 7») материала для карточки."""
    host = urlsplit(item.url or "").netloc.lower()
    platform = "YouTube" if "youtu" in host else "Telegram" if host == "t.me" else None
    if item.source_type == "podcast":
        head, separator, about = item.title.partition(": ")
        match = re.search(r"«(.+?)».*?вып\.\s*([0-9]+)", head)
        parts = [platform, match[1] if match else None, t("app.task.episode", n=match[2]) if match else None]
        title = (about[:1].upper() + about[1:]) if separator and about else item.title
        return title, " · ".join(part for part in parts if part) or None
    return item.title, platform if item.source_type == "video" else None


def material_card(
    ctx: HabitContext, item: ContentItem, studied: set[int], infos: dict[int, path.LevelInfo],
) -> Card:
    level = infos.get(item.level_id) if item.level_id is not None else None
    return build_material_card(
        item, studied=item.id in studied, is_new=content_progress.is_new(item, studied, ctx.now),
        level_position=level.position if level else None, t=ctx.t,
        study=lambda: ctx.button(ctx.t("app.task.study"), f"study:{item.id}", partial(study_material, ctx, item.id)),
    )


def build_material_card(
    item: ContentItem, *, studied: bool, is_new: bool, level_position: int | None, study: Callable[[], Action],
    t: Labels = DEFAULT_LABELS,
) -> Card:
    """Карточка материала. `study` вызывается, только если материал можно изучить."""
    ready = content.item_ready(item)
    url = content.item_url(item) if ready else None
    can_open = bool(url and urlsplit(url).scheme == "https")
    body = item.body if ready else t(NOT_READY.get(item.source_type, "app.task.not_ready"))
    if ready and not body and not can_open:
        body = t("app.task.link_needed")
    kind = library.item_kind(item)
    title, source = material_source(item, t)
    action = study() if ready and (can_open or (item.body or "").strip()) else None
    return Card(
        title=f"{library.ICONS.get(item.source_type, '')} {item.title}".strip(),
        text=body or None,
        actions=[Action(label="Открыть материал", url=url)] if can_open else None,
        view=MaterialView(
            kind=kind, title=title, text=body or None,
            meta=" · ".join(filter(None, (
                t(f"app.task.kind_{kind}"),
                t("app.task.material_level", level=level_position) if level_position is not None else None,
            ))),
            source=source, url=url if can_open else None, study=action, ready=ready, studied=studied,
            is_new=is_new,
        ),
    )


async def assignment_screen(ctx: HabitContext, assignment: Assignment, page: Page) -> Screen:
    session, uid = ctx.session, ctx.user_id
    basis = path.assignment_basis(assignment)
    infos = await path.level_infos(session)
    direction = await session.get(Direction, assignment.direction_code)
    week = await stats.display_week(session, uid)
    progress = next((
        item for item in await path.current_week_progress(session, uid, week, [assignment])
        if item.assignment.id == assignment.id
    ), None) if assignment.status == "active" else None
    info = infos.get(assignment.level_id)
    prep_action = None
    if assignment.level_snapshot.get("prep_step_text") and assignment.prep_step_done_at is None and any(
        a.id == assignment.id for a in await assignments.current_prep_assignments(session, uid, week)
    ):
        prep_action = ctx.button(
            ctx.t("app.common.done"), f"prep-later:{week}:{assignment_version(assignment)}",
            partial(complete_preparation, ctx, assignment.id),
        )
    materials = await level_materials(session, assignment.level_id)
    studied = await content_progress.studied_ids(session, uid)
    return build_assignment_screen(
        page=page, direction=direction, assignment=assignment, basis=basis,
        level_position=info.position if info else 1,
        difficulty=path.snapshot_difficulty(assignment, infos),
        week_done=progress.credited if progress else None, week_total=basis.per_week if progress else None,
        prep_action=prep_action, materials=materials,
        material=lambda item: material_card(ctx, item, studied, infos), t=ctx.t,
    )


def build_assignment_screen(
    *, page: Page, direction: Direction, assignment: Assignment, basis: path.AssignmentBasis, level_position: int,
    difficulty: int, week_done: int | None, week_total: int | None, prep_action: Action | None,
    materials: list[ContentItem], material: Callable[[ContentItem], Card], t: Labels = DEFAULT_LABELS,
) -> Screen:
    """Экран «О задании». Без базы: все данные передаёт вызывающий, в том числе предпросмотр редактора."""
    snap = assignment.level_snapshot
    hero = HeroTask(
        emoji=direction.emoji, title=basis.title, direction=direction.title, level=level_position,
        difficulty=difficulty, week_done=week_done, week_total=week_total,
    )
    task = basis.plan_b_task or basis.task
    if basis.typed or snap.get("required_params"):
        task = basis.report_text or task
    chips = [t("app.task.chip_week", per_week=basis.per_week)]
    window = None
    rules = snap.get("rules") or {}
    minutes = rules.get("wake_window_minutes")
    if basis.plan_b:
        minutes = rules.get("plan_b_wake_window_minutes", minutes)
    start = (assignment.params or {}).get("wake_window_start")
    if minutes and start:
        begin = datetime.strptime(start, "%H:%M")
        window = TimeWindow(from_=begin.strftime("%H:%M"), to=(begin + timedelta(minutes=int(minutes))).strftime("%H:%M"))
        hours, rest = divmod(int(minutes), 60)
        chips.insert(0, t("app.task.chip_window", duration=f"{hours} ч" if not rest else f"{int(minutes)} мин"))
    if basis.report_scope == "night":
        chips.append(t("app.task.chip_night"))
    if basis.plan_b:
        chips.append(t("app.task.chip_plan_b"))
    if basis.accelerated:
        chips.append(t("app.task.chip_fast"))
    if basis.requires_composition:
        chips.append(t.plural("app.task.chip_composition", basis.per_week - 2))
    cards = [Card(title="Задание", text=task, view=TaskWhatView(text=task, chips=chips, window=window))]
    if snap.get("why_text"):
        cards.append(Card(title="Зачем", text=snap["why_text"], view=WhyView(text=snap["why_text"])))
    if snap.get("prep_step_text"):
        done = assignment.prep_step_done_at is not None
        action = None if done else prep_action
        cards.append(Card(
            title="Подготовка", text=snap["prep_step_text"], actions=[action] if action else None,
            view=PrepView(
                points=POINTS["prep_step"], title=t("app.task.prep_title"), text=snap["prep_step_text"], done=done,
                action=action,
            ),
        ))
    watch = [item for item in materials if library.item_kind(item) in ("video", "podcast")]
    read = [item for item in materials if library.item_kind(item) not in ("video", "podcast")]
    for label, group in ((t("app.task.watch"), watch), (t("app.task.read"), read)):
        if group:
            cards.append(heading(label))
            cards.extend(material(item) for item in group)
    return Screen(page=page, title=basis.title, hero=hero, cards=cards)


async def level_materials(session, level_id: int) -> list[ContentItem]:
    return list((await session.scalars(
        select(ContentItem).where(ContentItem.level_id == level_id, ContentItem.role.in_(content.ROLES))
        .order_by(ContentItem.position, ContentItem.id)
    )).all())


def filter_card(
    items: list[ContentItem], kind: str | None, all_target: str, kind_target: str, t: Labels,
) -> Card:
    """Чипы типов материала; показываются только типы, которые есть в списке (и выбранный)."""
    by_kind = {k: sum(library.item_kind(i) == k for i in items) for k in library.KINDS}
    everything = t("app.library.all")
    labels = {k: t(f"app.library.filter_{k}") for k in library.KINDS}
    chips = [FilterItem(
        label=everything, count=len(items), selected=kind is None,
        open=navigation(everything, "library", all_target),
    ), *(FilterItem(
        label=labels[k], count=by_kind[k], selected=kind == k,
        open=navigation(labels[k], "library", f"{kind_target}:{k}"),
    ) for k in library.KINDS if by_kind[k] or k == kind)]
    return Card(title="Тип материала", actions=[chip.open for chip in chips], view=FilterView(items=chips))


async def levels_card(
    ctx: HabitContext, topic: str, levels: list[Assignment], infos: dict[int, path.LevelInfo],
    chosen: Assignment | None,
) -> Card:
    """Все уровни направления по порядку: начатые открываются, остальные показаны закрытыми."""
    direction = next(d for d in await path.direction_paths(ctx.session, ctx.user_id) if d.code == topic)
    active = set(await ctx.session.scalars(
        select(Level.position).where(Level.direction_code == topic, Level.is_active.is_(True))
    ))
    started = {infos[a.level_id].position: a for a in levels}
    row = []
    for level in direction.levels:
        a = started.get(level.position)
        if a is None:
            # Отключённый уровень остаётся в списке, только если ученик его начинал.
            if level.position not in active:
                continue
            row.append(LevelsRowItem(
                level=level.position, title=level.title, difficulty=level.difficulty, state="locked",
            ))
            continue
        title = a.level_snapshot["title"]
        row.append(LevelsRowItem(
            level=level.position, title=title, difficulty=path.snapshot_difficulty(a, infos),
            state="done" if a.status == "closed" else "current",
            open=navigation(title, "library", f"{topic}:lv:{a.id}"), selected=chosen is not None and a.id == chosen.id,
        ))
    general = LevelsRowGeneral(
        open=navigation("Общие материалы темы", "library", f"{topic}:0"), selected=chosen is None,
    )
    return Card(
        title="Мои уровни",
        actions=[general.open, *(item.open for item in row if item.open is not None)],
        view=LevelsRowView(general=general, items=row),
    )


def shelf_hint(title: str, studied: int, total: int, t: Labels) -> str | None:
    if not total or studied >= total:
        return None
    half = (total + 1) // 2
    target, key = (half, "app.library.hint_half") if studied < half else (total, "app.library.hint_full")
    return t.plural(key, target - studied, title=title)


async def library_screen(ctx: HabitContext) -> Screen:
    session, uid = ctx.session, ctx.user_id
    counts = await content_progress.shelf_counts(session, uid, ctx.now)
    directions = {d.code: d for d in await session.scalars(select(Direction))}
    if ctx.target is None:
        def topic_card(topic: str, *, separate: bool) -> Card:
            label = TOPICS[topic]
            emoji = directions[topic].emoji if topic in directions else TOPIC_EMOJI[topic]
            count = counts[topic]
            open_topic = navigation(label, "library", f"{topic}:0")
            return Card(
                title=f"{emoji} {label}", text=f"Изучено {count.studied} из {count.total}", actions=[open_topic],
                view=TopicView(
                    emoji=emoji, title=label, studied=count.studied, total=count.total, new_count=count.new,
                    separate=separate, open=open_topic,
                ),
            )

        about, note = ctx.t("app.library.about_title"), ctx.t("app.library.about_text")
        cards = [
            heading(ctx.t("app.library.for_tasks")),
            *(topic_card(topic, separate=False) for topic in ("nutrition", "sleep", "activity")),
            heading(ctx.t("app.library.separate")),
            topic_card("habits", separate=True),
            Card(title=about, text=note, view=ExplainView(title=about, text=note)),
        ]
        title = ctx.t("app.nav.library")
        hero = HeroTitle(title=title, text=ctx.t("app.library.lead"))
        return Screen(page="library", title=title, hero=hero, cards=cards)
    match = re.fullmatch(
        r"(nutrition|sleep|activity|habits):(?:(level|lv):)?([0-9]{1,19})(?::(post|video|podcast|card|template))?",
        ctx.target,
    )
    if match is None or (match[2] == "level" and match[4]):
        raise missing()
    topic, subpage, raw_number, kind = match.groups()
    number = int(raw_number)
    levels = await library.level_cards(session, uid, topic)
    chosen = None
    if subpage:
        # У «Привычек» уровней нет, поэтому для них список пуст и любой id отвергается.
        chosen = next((a for a in levels if a.id == number), None)
        if chosen is None:
            raise missing()
        if subpage == "level":
            return await assignment_screen(ctx, chosen, "library")
    infos = await path.level_infos(session)
    studied = await content_progress.studied_ids(session, uid)
    count = counts[topic]
    label = TOPICS[topic]
    emoji = directions[topic].emoji if topic in directions else TOPIC_EMOJI[topic]
    hero = HeroShelf(
        emoji=emoji, title=label, text=ctx.t(f"app.library.text_{topic}"), studied=count.studied, total=count.total,
        hint=shelf_hint(label, count.studied, count.total, ctx.t),
    )
    cards = [await levels_card(ctx, topic, levels, infos, chosen)] if levels else []
    if chosen is not None:
        everything = await level_materials(session, chosen.level_id)
        if everything:
            target = f"{topic}:lv:{chosen.id}"
            cards.append(filter_card(everything, kind, target, target, ctx.t))
        shown = [item for item in everything if kind is None or library.item_kind(item) == kind]
        cards.extend(material_card(ctx, item, studied, infos) for item in shown)
        if not shown:
            cards.append(Card(text=ctx.t("app.library.level_empty")))
        return Screen(page="library", title=label, hero=hero, cards=cards)
    everything = await library.topic_items(session, topic)
    if everything:
        cards.append(filter_card(everything, kind, f"{topic}:0", f"{topic}:0", ctx.t))
    result = await library.items_page(session, topic, number, kind)
    cards.extend(material_card(ctx, item, studied, infos) for item in result.items)
    suffix = f":{kind}" if kind else ""
    if result.items:
        prev = navigation(ctx.t("app.library.prev_page"), "library", f"{topic}:{result.page - 1}{suffix}") if result.page else None
        following = navigation(
            ctx.t("app.library.next_page"), "library", f"{topic}:{result.page + 1}{suffix}",
        ) if result.page + 1 < result.pages else None
        cards.append(Card(
            actions=[action for action in (prev, following) if action is not None] or None,
            view=PagerView(
                shown=result.page * library.PAGE_SIZE + len(result.items), total=result.total,
                prev=prev, next=following,
            ),
        ))
    else:
        cards.append(Card(text=ctx.t("app.library.topic_empty")))
    return Screen(page="library", title=label, hero=hero, cards=cards)


async def habit_screen(ctx: HabitContext) -> Screen:
    # Здесь, а не в вызывающем: предпросмотр админки строит экран с черновыми подписями той же дорогой.
    if ctx.t is DEFAULT_LABELS:
        ctx.t = await load_labels(ctx.session)
    if ctx.profile.onboarding_completed_at is None:
        ctx.page, ctx.target = "onboarding", None
        screen = await onboarding_screen(ctx)
    else:
        if ctx.page == "onboarding":
            ctx.page, ctx.target = "home", None
        if ctx.target is not None and ctx.page in ("home", "achievements"):
            raise missing()
        if ctx.page == "settings":
            screen = settings_screen(ctx)
        else:
            renderer = {
                "home": home_screen, "tasks": tasks_screen, "stats": stats_screen, "path": path_screen,
                "achievements": achievements_screen, "library": library_screen, "diary": diary_screen,
            }.get(ctx.page)
            if renderer is None:
                raise missing()
            screen = await renderer(ctx)
    screen.notice = ctx.notice
    screen.texts = ctx.t.client() or None
    return screen
