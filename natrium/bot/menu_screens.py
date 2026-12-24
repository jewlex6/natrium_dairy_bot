"""Экраны меню этапа 04 (фаза B): «Мои задания», «Путь», «Статистика», календарь, «Достижения», «Мои цели».

Только сборка текста и inline-клавиатуры из БД (без вызовов Telegram). Данные — сервисы: progression, rewards,
stats, path, content. Каждый экран — одно сообщение до 4096 символов (`clip` режет по строкам).
Тексты — bot_texts `menu.*`, `tasks.*`, `path.*`, `stats.*`, `ach.*`, `goals.*`.
"""

import html
from collections.abc import Callable
from datetime import datetime, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot import keyboards as kb
from natrium.config import Settings
from natrium.models import (
    Assignment,
    ChallengeCompletion,
    ChecklistLine,
    Direction,
    HabitCheck,
    PointsLedger,
    UserProfile,
)
from natrium.services import assignments as asg
from natrium.services.checklists import open_checklists, week_done_counts
from natrium.services.content import render_card
from natrium.services.path import TRANSITION_EXPLANATION, current_week_progress, direction_paths, level_bar
from natrium.services.progression import current_challenge, pending_setup_assignments
from natrium.services.progression_messages import CB_CARD, CB_CHALLENGE
from natrium.services.progression_rules import stage_of, stage_title
from natrium.services.rewards import CheckpointProgress, checkpoint_progress, list_achievements, rewards_overview
from natrium.services.rewards_rules import ACHIEVEMENT_BY_KEY, REASONS, days_word, weeks_word
from natrium.services.stats import (
    CAL_ORDER,
    WINDOW_EXPLANATION,
    MonthCalendar,
    UserStats,
    WindowStats,
    display_week,
    month_calendar,
    user_stats,
)
from natrium.services.texts import MONTHS_GENITIVE, load_texts, render
from natrium.services.users import get_profile

MAX_TEXT = 4000  # запас до лимита Telegram 4096


def clip(body: str, limit: int = MAX_TEXT) -> str:
    """Режет по границам строк, чтобы не разорвать HTML-теги."""
    if len(body) <= limit:
        return body
    kept: list[str] = []
    size = 0
    for line in body.split("\n"):
        if size + len(line) + 1 > limit - 2:
            break
        kept.append(line)
        size += len(line) + 1
    return "\n".join(kept) + "\n…"


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def is_tasks_message(message: object) -> bool:
    """Сообщение — экран «Мои задания» (в клавиатуре есть `mt:home`): отметки с него не должны подменять экран чек-листом."""
    markup = getattr(message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", None) or []
    return any(b.callback_data == kb.CB_TASKS_HOME for row in rows for b in row)


async def header(session: AsyncSession, user_id: int, now: datetime, title_key: str, **values: object) -> str:
    """«<b>Заголовок</b>\\nНеделя N · этап M «Название»» — отображение недели программы."""
    week = await display_week(session, user_id)
    stage = stage_of(week)
    t = await load_texts(session, ["menu.header", title_key])
    if week > 18:
        return f"{render(t[title_key], **values)}\nНеделя {week} · этап 5 завершён"
    return render(t["menu.header"], raw={"title": render(t[title_key], **values)}, week=week, stage=stage,
                  stage_title=stage_title(stage))


def times_phrase(n: int) -> str:
    """«1 раз», «4 раза», «5 раз»."""
    word = "раза" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "раз"
    return f"{n} {word}"


# --- «Мои задания» ----------------------------------------------------------------------------------------------

TASK_KEYS = [
    "menu.btn.back", "menu.btn.refresh", "menu.btn.why", "menu.btn.tips", "menu.btn.preps", "menu.btn.weekly",
    "menu.btn.challenge", "menu.btn.challenge_done", "menu.btn.setup", "tasks.empty", "tasks.what", "tasks.line",
    "tasks.freq_same", "tasks.freq_own", "tasks.week", "tasks.cp_weeks", "tasks.cp_accelerated",
    "tasks.cp_now", "tasks.cp_raise", "tasks.cp_plan_b", "tasks.cp_passed", "tasks.next", "tasks.next_advanced",
    "tasks.next_unlock", "tasks.next_maintenance", "tasks.maintenance", "tasks.pending", "tasks.challenge",
    "tasks.goals", "tasks.nearest", "tasks.habits", "tasks.habit_yes", "tasks.habit_sometimes", "tasks.habit_no",
    "tasks.habit_none", "tasks.week_word",
]


def checkpoint_text(t: dict[str, str], a: Assignment, cp: CheckpointProgress | None) -> str:
    """Что нужно для чек-пойнта: обычный, ускоренный, ниже цели, План Б."""
    if a.checkpoint_week is not None:
        return t["tasks.cp_passed"]
    if cp is None:
        return ""
    if cp.kind == "plan_b":
        return t["tasks.cp_plan_b"]
    if cp.kind == "raise":
        return render(t["tasks.cp_raise"], per_week=cp.per_week, target=cp.target)
    if cp.weeks_left <= 0:
        return t["tasks.cp_now"]
    if cp.accelerated:
        return t["tasks.cp_accelerated"]
    target = f"{cp.target} из 7" if a.level_snapshot.get("cadence") == "daily" else times_phrase(cp.target)
    return render(t["tasks.cp_weeks"], left=f"{cp.weeks_left} {weeks_word(cp.weeks_left)}", target=target)


async def _open_weekly_lines(session: AsyncSession, user_id: int, now: datetime) -> dict[int, ChecklistLine]:
    """assignment_id → неотвеченная недельная строка открытых чек-листов."""
    result: dict[int, ChecklistLine] = {}
    for cl in await open_checklists(session, user_id, now=now):
        for line in (await session.scalars(
            select(ChecklistLine).where(
                ChecklistLine.checklist_id == cl.id, ChecklistLine.kind.in_(("weekly_offplan", "weekly_planned")),
                ChecklistLine.answer.is_(None)).order_by(ChecklistLine.position)
            .execution_options(populate_existing=True)
        )).all():
            result.setdefault(line.assignment_id, line)
    return result


async def _habits(session: AsyncSession, user_id: int, t: dict[str, str]) -> list[str]:
    """Закреплённые привычки (closed/consolidated без активной копии-возврата) с последним ответом проверки."""
    copy = Assignment.__table__.alias("copy")
    habits = (await session.execute(
        select(Assignment, Direction)
        .join(Direction, Direction.code == Assignment.direction_code)
        .where(
            Assignment.user_id == user_id, Assignment.status == "closed", Assignment.close_reason == "consolidated",
            ~exists().where(copy.c.return_of_assignment_id == Assignment.id,
                            copy.c.status.in_(("setup", "scheduled", "active", "deferred"))),
        )
        .order_by(Direction.position, Assignment.id)
    )).all()
    lines = []
    for a, d in habits:
        answer = await session.scalar(
            select(HabitCheck.answer).where(HabitCheck.assignment_id == a.id, HabitCheck.answer.is_not(None))
            .order_by(HabitCheck.program_week.desc()).limit(1)
        )
        state = t[f"tasks.habit_{answer}"] if answer else t["tasks.habit_none"]
        lines.append(f"{html.escape(d.emoji)} {html.escape(a.level_snapshot['title'])} — {state}")
    return lines


async def build_tasks(
    session: AsyncSession, user_id: int, now: datetime, settings: Settings
) -> tuple[str, InlineKeyboardMarkup]:
    t = await load_texts(session, TASK_KEYS)
    week = await display_week(session, user_id)
    directions = {d.code: d for d in (await session.scalars(select(Direction).order_by(Direction.position))).all()}
    paths = {p.code: p for p in await direction_paths(session, user_id)}
    counts = await week_done_counts(session, user_id, week)
    cps = {c.direction: c for c in await checkpoint_progress(session, user_id)}
    weekly = await _open_weekly_lines(session, user_id, now)
    pending = await pending_setup_assignments(session, user_id)
    blocks: list[str] = [await header(session, user_id, now, "menu.title.tasks")]
    rows = [[button(t["menu.btn.preps"], kb.CB_TASKS_PREP)]]
    goals: list[str] = []
    nearest: tuple[int, str, str] | None = None

    actives = [a for a in await asg.active_assignments(session, user_id) if not paths[a.direction_code].maintenance]
    for a in actives:
        d, snap, dp = directions[a.direction_code], a.level_snapshot, paths[a.direction_code]
        per_week, target = asg.week_target(a), a.target_per_week or snap["target_per_week"]
        lines = [f"<b>{html.escape(d.emoji)} {html.escape(snap['title'])}</b>"]
        task = (snap.get("task_text") or "").strip()
        if task:
            lines.append(render(t["tasks.what"], task=task))
        line_text = asg.render_line_text(snap, a.params, plan_b=a.plan_b, per_week=asg.week_target(a))
        if line_text and html.escape(task, quote=False) != line_text:
            lines.append(render(t["tasks.line"], raw={"line": line_text}))
        daily = snap.get("cadence") == "daily"
        lines.append(render(t["tasks.freq_own" if per_week < target else "tasks.freq_same"],
                            per_week=times_phrase(per_week), target=f"{target} из 7" if daily else times_phrase(target)))
        lines.append(render(t["tasks.week"], done=counts.get(a.id, 0), target=per_week))
        cp = checkpoint_text(t, a, cps.get(a.direction_code))
        if cp:
            lines.append(cp)
        position = next((p.position for p in dp.levels if p.assignment_id == a.id), None)
        nxt = next((p for p in dp.levels if p.state != "done" and (position is None or p.position > position)), None)
        if nxt is not None:
            lines.append(render(t["tasks.next_advanced" if nxt.tier == "advanced" else "tasks.next"], title=nxt.title))
        else:
            lines.append(t["tasks.next_maintenance"])
        blocks.append("\n".join(lines))
        goals.append(f"{d.emoji} {per_week}")
        progress = cps.get(a.direction_code)
        if progress is not None and progress.kind == "weeks" and progress.weeks_left > 0:
            if nearest is None or progress.weeks_left < nearest[0]:
                nearest = (progress.weeks_left, d.emoji, d.title)
        # эмодзи направления — как в заголовке блока задания: видно, к какому заданию кнопка
        rows.append([button(f"{d.emoji} {t['menu.btn.why']}", f"mt:why:{a.id}"),
                     button(f"{d.emoji} {t['menu.btn.tips']}", f"mt:tips:{a.id}")])
        line = weekly.get(a.id)
        if line is not None:
            rows.append([button(render(t["menu.btn.weekly"], title=snap["title"]),
                                f"cl:{line.id}:{'d' if line.kind == 'weekly_planned' else 'e'}")])

    for code, dp in paths.items():
        if dp.maintenance:
            blocks.append(render(t["tasks.maintenance"], emoji=dp.emoji, title=dp.title))
            if dp.code == "nutrition":
                blocks.append("Правило 80/20: 80% еды — по закреплённым привычкам, 20% — без чувства вины.")
    for a in pending:
        d = directions[a.direction_code]
        blocks.append(render(t["tasks.pending"], emoji=d.emoji, title=a.level_snapshot["title"]))
        rows.append([button(render(t["menu.btn.setup"], title=a.level_snapshot["title"]), f"{CB_CARD}{a.id}")])
    if not actives and not pending and not any(p.maintenance for p in paths.values()):
        blocks.append(t["tasks.empty"])

    challenge = await current_challenge(session, user_id)
    if challenge is not None:
        completed = await session.scalar(select(exists().where(
            ChallengeCompletion.user_id == user_id, ChallengeCompletion.program_week == challenge.week)))
        blocks.append(render(t["tasks.challenge"], text=challenge.text))
        rows.append([button(t["menu.btn.challenge_done" if completed else "menu.btn.challenge"],
                            f"{CB_CHALLENGE}{challenge.week}")])
    if goals:
        summary = render(t["tasks.goals"], goals=" · ".join(goals))
        if nearest is not None:
            summary += "\n" + render(t["tasks.nearest"], emoji=nearest[1], title=nearest[2],
                                     left=f"{nearest[0]} {weeks_word(nearest[0])}")
        blocks.append(summary)
    habits = await _habits(session, user_id, t)
    if habits:
        blocks.append(render(t["tasks.habits"], raw={"habits": "\n".join(habits[:8])}))
    rows.append([button(t["menu.btn.refresh"], kb.CB_TASKS_HOME)])
    return clip("\n\n".join(blocks)), InlineKeyboardMarkup(inline_keyboard=rows)


async def build_preparations(session: AsyncSession, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    t = await load_texts(session, [
        "menu.btn.preps", "menu.btn.tasks", "tasks.preps.counter", "tasks.preps.help", "tasks.preps.empty",
        "tasks.preps.item", "tasks.preps.done", "tasks.preps.todo", "tasks.preps.mark",
    ])
    week = await display_week(session, user_id)
    assignments = await asg.current_prep_assignments(session, user_id, week)
    directions = {d.code: d for d in await session.scalars(select(Direction))}
    done = sum(a.prep_step_done_at is not None for a in assignments)
    blocks = [
        f"<b>{html.escape(t['menu.btn.preps'])}</b>",
        render(t["tasks.preps.counter"], done=done, total=len(assignments)),
        t["tasks.preps.help"],
    ]
    rows: list[list[InlineKeyboardButton]] = []
    if not assignments:
        blocks.append(t["tasks.preps.empty"])

    for number, a in enumerate(assignments, 1):
        d, snap = directions[a.direction_code], a.level_snapshot
        title = snap["title"]
        status = t["tasks.preps.done" if a.prep_step_done_at is not None else "tasks.preps.todo"]
        blocks.append(render(t["tasks.preps.item"], number=number, raw={
            "emoji": compact_snapshot_text(d.emoji, 12),
            "direction": compact_snapshot_text(d.title, 80),
            "title": compact_snapshot_text(title, 160),
            "step": compact_snapshot_text(snap["prep_step_text"], 950),
            "status": status,
        }))
        if a.prep_step_done_at is None:
            short_title = " ".join(title.split())
            if len(short_title) > 34:
                short_title = short_title[:33].rstrip() + "…"
            # Клавиатура использует обычный текст, Telegram не разбирает в ней HTML.
            label = render(t["tasks.preps.mark"], number=number, raw={"emoji": d.emoji, "title": short_title})
            rows.append([button(label, f"{kb.CB_TASKS_PREP_DONE}{a.id}")])

    rows.append([button(t["menu.btn.tasks"], kb.CB_TASKS_HOME)])
    return clip("\n\n".join(blocks)), InlineKeyboardMarkup(inline_keyboard=rows)


# --- карточки «Зачем / Как / Глубже» (общие для «Мои задания» и «Библиотеки») ----------------------------------------------

ROLE_BY_CODE = {"why": "why", "tips": "how", "deep": "deep"}
ROLE_CODES = tuple(ROLE_BY_CODE)


async def build_card_screen(
    session: AsyncSession, a: Assignment, code: str, settings: Settings, *, nav: Callable[[str], str], back: str,
) -> tuple[str, InlineKeyboardMarkup]:
    """Карточка того же рендера, что у фазы A (`render_card`); посты канала показываются ссылками.

    nav(code) → callback переключения на карточку why|tips|deep, back — callback кнопки «← Назад».
    """
    t = await load_texts(session, ["menu.btn.why", "menu.btn.tips", "menu.btn.deep", "menu.btn.back"])
    cards = await render_card(session, a, ROLE_BY_CODE[code], copy_enabled=False, channel=settings.content_channel)
    switch = [
        button(("• " if c == code else "") + t[f"menu.btn.{c}"], nav(c)) for c in ROLE_CODES
    ]
    markup = InlineKeyboardMarkup(inline_keyboard=[switch, [button(t["menu.btn.back"], back)]])
    return clip(cards[0].body), markup


# --- «Путь» --------------------------------------------------------------------------------------------------------------------

async def build_path(session: AsyncSession, user_id: int, now: datetime) -> tuple[str, InlineKeyboardMarkup | None]:
    t = await load_texts(session, [
        "path.level_done", "path.level_current", "path.level_pending", "path.level_scheduled", "path.level_locked", "path.advanced",
        "path.direction", "path.direction_done", "path.footer",
        "tasks.maintenance", "tasks.nearest",
    ])
    task_t = await load_texts(session, TASK_KEYS)
    cps = {c.direction: c for c in await checkpoint_progress(session, user_id)}
    actives = {a.direction_code: a for a in await asg.active_assignments(session, user_id)}
    blocks = [await header(session, user_id, now, "menu.title.path")]
    nearest: tuple[int, str, str] | None = None
    for dp in await direction_paths(session, user_id):
        key = "path.direction_done" if dp.maintenance else "path.direction"
        head = render(t[key], emoji=dp.emoji, title=dp.title, position=dp.current_index, total=dp.total,
                      bar=level_bar(dp.current_index, dp.total))
        lines = [head]
        for level in dp.levels:
            tail = ""
            if level.tier == "advanced":
                tail = f" · {t['path.advanced']}"
            if level.state == "current":
                a = actives.get(dp.code)
                text_ = checkpoint_text(task_t, a, cps.get(dp.code)) if a else ""
                if text_:
                    tail += "\n     " + text_
                progress = cps.get(dp.code)
                if progress is not None and progress.kind == "weeks" and progress.weeks_left > 0 and (
                        nearest is None or progress.weeks_left < nearest[0]):
                    nearest = (progress.weeks_left, dp.emoji, dp.title)
            lines.append(render(t[f"path.level_{level.state}"], position=level.position, title=level.title) + tail)
        blocks.append("\n".join(lines))
    if nearest is not None:
        blocks.insert(1, render(t["tasks.nearest"], emoji=nearest[1], title=nearest[2],
                                left=f"{nearest[0]} {weeks_word(nearest[0])}"))
    blocks.append(t["path.footer"])
    markup = InlineKeyboardMarkup(inline_keyboard=[[button("Как считается прогресс", kb.CB_PATH_BASIS)]])
    return clip("\n\n".join(blocks)), markup


# --- «Статистика» и календарь -------------------------------------------------------------------------------------------


def window_lines(t: dict[str, str], w: WindowStats) -> tuple[str, list[str]]:
    """(строка заполнения, строки выполнения по направлениям) для окна."""
    label = render(t["stats.window_label"], n=w.size)
    if w.valid_days == 0:
        empty = "нет дней для расчёта" if w.closed_days else t["stats.no_days"]
        return f"{label}: {empty}", [empty]
    fill = render(t["stats.window_line"], label=label, part=w.filled_days, whole=w.valid_days, pct=w.fill_percent)
    rows = []
    for d in w.directions:
        name = f"{d.emoji} {d.title}"
        if d.opportunities == 0:
            rows.append(f"{html.escape(name)}: {t['stats.no_tasks']}")
        else:
            rows.append(render(t["stats.window_line"], label=name, part=d.done, whole=d.opportunities, pct=d.percent))
    return fill, rows


def stats_text(t: dict[str, str], s: UserStats) -> list[str]:
    blocks = [
        render(t["stats.streak"], streak=s.streak, days=days_word(s.streak), best=s.best_streak, freezes=s.freezes),
    ]
    points = render(t["stats.points"], points=s.points, status=s.status_title)
    if s.next_status_title is not None and s.points_to_next is not None:
        points += "\n" + render(t["stats.next_status"], left=s.points_to_next, status=s.next_status_title)
    else:
        points += "\n" + t["stats.last_status"]
    blocks.append(points)
    windows = [(window.size, *window_lines(t, window)) for window in s.windows]
    blocks.append("\n".join([t["stats.fill_head"], *(fill for _, fill, _ in windows)]))
    for size, _, execution in windows:
        blocks.append("\n".join([
            render(t["stats.exec_head"], days=render(t["stats.window_label"], n=size)), *execution,
        ]))
    levels = []
    for dp in s.levels:
        key = "stats.level_done" if dp.maintenance else "stats.level_line"
        levels.append(render(t[key], emoji=dp.emoji, title=dp.title, position=dp.current_index, total=dp.total,
                             bar=level_bar(dp.current_index, dp.total)))
    blocks.append(t["stats.levels_head"] + "\n" + "\n".join(levels))
    return blocks


STATS_KEYS = [
    "stats.streak", "stats.points", "stats.next_status", "stats.last_status", "stats.fill_head", "stats.exec_head",
    "stats.window_line", "stats.window_label", "stats.no_days", "stats.no_tasks", "stats.levels_head",
    "stats.level_line", "stats.level_done", "menu.btn.calendar", "stats.legend", "menu.btn.stats",
    "menu.title.calendar",
]


def cal_cb(year: int, month: int) -> str:
    return f"{kb.CB_STATS}cal:{year:04d}-{month:02d}"


async def build_stats(session: AsyncSession, user_id: int, now: datetime) -> tuple[str, InlineKeyboardMarkup]:
    t = await load_texts(session, STATS_KEYS)
    s = await user_stats(session, user_id, now)
    tz = (await get_profile(session, user_id)).timezone  # type: ignore[union-attr]
    from natrium.services.schedule import local_today

    today = local_today(now, tz)
    body = "\n\n".join([await header(session, user_id, now, "menu.title.stats"), *stats_text(t, s)])
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [button(t["menu.btn.calendar"], cal_cb(today.year, today.month))],
        [button("Как считается прогресс", kb.CB_STATS_BASIS)],
    ])
    return clip(body), markup


def compact_snapshot_text(value: str, limit: int) -> str:
    """Ограничивает вклад редактируемого текста снимка до экранирования для Telegram."""
    value = " ".join(value.split())
    parts = []
    size = 0
    for char in value:
        escaped = html.escape(char, quote=False)
        size += len(escaped) + (ord(char) > 0xFFFF)
        if size >= limit:
            return "".join(parts) + "…"
        parts.append(escaped)
    return "".join(parts)


async def build_stats_basis(
    session: AsyncSession, user_id: int, *, from_path: bool = False,
) -> tuple[str, InlineKeyboardMarkup]:
    week = await display_week(session, user_id)
    progress = await current_week_progress(session, user_id, week)
    blocks = ["<b>Как считается прогресс</b>", *WINDOW_EXPLANATION, *TRANSITION_EXPLANATION]
    if progress:
        blocks.append(f"<b>Условия недели {week} по снимкам заданий</b>")
    for row in progress:
        basis = row.basis
        lines = [f"<b>{compact_snapshot_text(basis.title, 120)}</b>"]
        lines.append(f"Цель уровня — {basis.target} в неделю. Ваша частота на этой неделе — {basis.per_week}. "
                     f"Зачтено {row.credited} из {basis.per_week}.")
        if basis.plan_b:
            lines.append("Действует План Б.")
        elif basis.accelerated:
            lines.append("Действует ускорение.")
        if row.assignment.checkpoint_week is not None:
            lines.append("Чек-поинт уже пройден.")
        for note in (basis.report_scope_text, basis.composition_text, row.workout_progress_text):
            if note:
                lines.append(note)
        if basis.task:
            lines.append(compact_snapshot_text(basis.task, 175))
        if basis.report_text and basis.report_text != basis.task:
            lines.append(compact_snapshot_text(basis.report_text, 175))
        blocks.append("\n".join(lines))
    back_key, back_cb = ("menu.btn.path", kb.CB_PATH_HOME) if from_path else ("menu.btn.stats", f"{kb.CB_STATS}home")
    t = await load_texts(session, [back_key])
    markup = InlineKeyboardMarkup(inline_keyboard=[[button(t[back_key], back_cb)]])
    return clip("\n\n".join(blocks)), markup


def calendar_text(t: dict[str, str], cal: MonthCalendar) -> str:
    rows = ["пн вт ср чт пт сб вс"]
    for week in cal.weeks:
        days = [c.day for c in week if c.day is not None]
        label = f"{days[0].day}–{days[-1].day}" if len(days) > 1 else str(days[0].day)
        rows.append(" ".join(c.symbol for c in week) + f"  · {label}")
    summary = " · ".join(f"{s} {cal.counts[s]}" for s in CAL_ORDER if cal.counts.get(s))
    parts = [render(t["menu.title.calendar"], month=cal.title), "\n".join(rows)]
    if summary:
        parts.append(summary)
    parts.append(t["stats.legend"])
    return "\n\n".join(parts)


async def build_calendar(
    session: AsyncSession, user_id: int, year: int, month: int, now: datetime
) -> tuple[str, InlineKeyboardMarkup]:
    t = await load_texts(session, STATS_KEYS)
    cal = await month_calendar(session, user_id, year, month, now)
    nav = []
    if cal.prev_month:
        nav.append(button("◀️", cal_cb(*cal.prev_month)))
    nav.append(button(cal.title, cal_cb(cal.year, cal.month)))
    if cal.next_month:
        nav.append(button("▶️", cal_cb(*cal.next_month)))
    markup = InlineKeyboardMarkup(inline_keyboard=[nav, [button(t["menu.btn.stats"], f"{kb.CB_STATS}home")]])
    return clip(calendar_text(t, cal)), markup


# --- «Достижения» --------------------------------------------------------------------------------------------------------------------

async def build_achievements(session: AsyncSession, user_id: int, now: datetime) -> tuple[str, None]:
    t = await load_texts(session, [
        "stats.points", "stats.next_status", "stats.last_status", "ach.points_head", "ach.points_none",
        "ach.got_head", "ach.closed_head", "ach.got_line", "ach.closed_line", "ach.none_yet",
        *(f"ach.reason.{r}" for r in REASONS),
    ])
    overview = await rewards_overview(session, user_id)
    head = render(t["stats.points"], points=overview.points, status=overview.status_title)
    if overview.next_status_title is not None and overview.next_status_points is not None:
        head += "\n" + render(t["stats.next_status"], left=max(overview.next_status_points - overview.points, 0),
                              status=overview.next_status_title)
    else:
        head += "\n" + t["stats.last_status"]
    rows = (await session.execute(
        select(PointsLedger.reason, func.sum(PointsLedger.points)).where(
            PointsLedger.user_id == user_id, PointsLedger.reason.in_(REASONS),
            PointsLedger.created_at > now - timedelta(days=7))
        .group_by(PointsLedger.reason)
    )).all()
    by_reason = {r: int(p) for r, p in rows if p}
    if by_reason:
        parts = [f"+{by_reason[r]} {t[f'ach.reason.{r}']}" for r in REASONS if r in by_reason]
        week_block = render(t["ach.points_head"], total=sum(by_reason.values())) + "\n" + " · ".join(parts)
    else:
        week_block = t["ach.points_none"]
    tz = (await get_profile(session, user_id)).timezone  # type: ignore[union-attr]
    from zoneinfo import ZoneInfo

    views = await list_achievements(session, user_id)
    got, closed = [v for v in views if v.unlocked_at], [v for v in views if not v.unlocked_at]
    got_lines = []
    for v in got:
        local = v.unlocked_at.astimezone(ZoneInfo(tz))  # type: ignore[union-attr]
        got_lines.append(render(t["ach.got_line"], icon=v.icon, title=v.title,
                                date=f"{local.day} {MONTHS_GENITIVE[local.month - 1]}"))
    blocks = [await header(session, user_id, now, "menu.title.achievements"), head, week_block,
              render(t["ach.got_head"], n=len(got)) + "\n" + ("\n".join(got_lines) if got_lines else t["ach.none_yet"])]
    if closed:
        blocks.append(render(t["ach.closed_head"], n=len(closed)) + "\n" + "\n".join(
            render(t["ach.closed_line"], title=v.title, condition=v.condition) for v in closed))
    assert all(v.key in ACHIEVEMENT_BY_KEY for v in views)
    return clip("\n\n".join(blocks)), None


# --- «Мои цели» -------------------------------------------------------------------------------------------------------------------------

async def build_goals(session: AsyncSession, profile: UserProfile) -> tuple[str, InlineKeyboardMarkup]:
    t = await load_texts(session, ["goals.screen", "goals.empty", "menu.btn.goal_long", "menu.btn.goal_short",
                                   "menu.btn.settings"])
    body = render(t["goals.screen"], long=profile.goal_long or t["goals.empty"],
                  short=profile.goal_short or t["goals.empty"])
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [button(t["menu.btn.goal_long"], "st:goal:long")],
        [button(t["menu.btn.goal_short"], "st:goal:short")],
        [button(t["menu.btn.settings"], "st:home")],
    ])
    return clip(body), markup
