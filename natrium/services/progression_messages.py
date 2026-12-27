"""Тексты и клавиатуры сообщений прогрессии: предложения, чек-поинт, проверка привычек, итог недели.

Модуль рендерит готовые (текст, клавиатура) из данных и таблицы bot_texts. Пользовательский ввод и тексты
каталога экранируются. Формат callback_data (каждый ≤ 64 байт):
  po:<offer_id>:<option>   option: f:<n> | keep | stay | plan_b | main | tips | return
  pc:<assignment_id>       «Настроить новое задание» (карточка нового уровня)
  hc:<check_id>:y|s|n      проверка закреплённой привычки
  mc:<week>                «Челлендж выполнен»
"""

import html
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import Assignment, ContentItem, Direction, HabitCheck, ProgressOffer
from natrium.services.level_variants import ALTERNATIVE_VARIANT, MAIN_VARIANT, VARIANT_OPTIONS
from natrium.services.progression_rules import counted_days, NUTRITION_80_20, STAGE_NEXT
from natrium.services.texts import load_texts, render, text

CB_OFFER = "po:"
CB_CARD = "pc:"
CB_HABIT = "hc:"
CB_CHALLENGE = "mc:"

HABIT_CODES = {"y": "yes", "s": "sometimes", "n": "no"}


def times_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "раз"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "раза"
    return "раз"


def freq_phrase(snap: dict[str, Any], n: int) -> str:
    """«4 из 7 дней» для ежедневных, «2 раза в неделю» для недельных."""
    if snap["cadence"] == "daily":
        return f"{n} из 7 дней"
    return f"{n} {times_word(n)} в неделю"


def direction_head(direction: Direction, snap: dict[str, Any]) -> str:
    return f"{direction.emoji} <b>{html.escape(direction.title)}: {html.escape(snap['title'])}</b>"


# --- предложения -------------------------------------------------------------------------------

async def option_label(session: AsyncSession, option: str, snap: dict[str, Any]) -> str:
    if option.startswith("f:"):
        return freq_phrase(snap, int(option[2:]))
    return await text(session, f"progress.opt.{option}")


async def offer_keyboard(
    session: AsyncSession, offer_id: int, options: list[str], snap: dict[str, Any]
) -> InlineKeyboardMarkup:
    freq, other = [], []
    for option in options:
        button = InlineKeyboardButton(
            text=await option_label(session, option, snap), callback_data=f"{CB_OFFER}{offer_id}:{option}"
        )
        (freq if option.startswith("f:") else other).append(button)
    rows = ([freq] if freq else []) + [[b] for b in other]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def render_offer(
    session: AsyncSession, offer: ProgressOffer, a: Assignment, direction: Direction
) -> tuple[str, InlineKeyboardMarkup]:
    snap = a.level_snapshot
    from natrium.services.assignments import week_target

    per_week = week_target(a)
    body = await text(
        session, f"progress.offer.{offer.kind}", raw={"head": direction_head(direction, snap)},
        freq=freq_phrase(snap, per_week), target=freq_phrase(snap, a.target_per_week or snap["target_per_week"]),
        plan_b=snap.get("plan_b_text") or "",
    )
    return body, await offer_keyboard(session, offer.id, list(offer.options), snap)


async def settle_offer_text(
    session: AsyncSession, option: str, snap: dict[str, Any], *, immediate: bool
) -> str:
    """Итог ответа на предложение (правка сообщения). immediate — изменение действует уже на этой неделе."""
    when = await text(session, "progress.when.now" if immediate else "progress.when.next_week")
    if option.startswith("f:"):
        return await text(session, "progress.settled.f", freq=freq_phrase(snap, int(option[2:])), when=when)
    return await text(session, f"progress.settled.{option}", when=when, plan_b=snap.get("plan_b_text") or "")


async def render_tips(session: AsyncSession, a: Assignment, direction: Direction) -> str:
    """Советы по привычке: «зачем» уровня и материалы (готовые — ссылкой, остальные — «ещё не готов»)."""
    snap = a.level_snapshot
    items = (await session.scalars(
        select(ContentItem).where(ContentItem.level_id == a.level_id).order_by(ContentItem.position)
    )).all()
    lines = []
    for item in items:
        title = html.escape(item.title)
        if item.status == "ready" and item.url:
            lines.append(f"• <a href=\"{html.escape(item.url, quote=True)}\">{title}</a>")
        else:
            lines.append(f"• {title} — ещё не готов")
    materials = "\n".join(lines) or await text(session, "progress.tips.no_materials")
    return await text(
        session, "progress.tips", raw={"head": direction_head(direction, snap), "materials": materials},
        why=snap.get("why_text") or "",
    )


# --- чек-поинт ---------------------------------------------------------------------------------

async def render_checkpoint(
    session: AsyncSession, a: Assignment, direction: Direction, *, next_snap: dict[str, Any] | None,
    setup_id: int | None, goal: str | None, program_done: bool = False, praise: str | None = None,
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Сообщение чек-поинта; praise — фраза набора `checkpoint` в начале (этап 04)."""
    body, markup = await _render_checkpoint(
        session, a, direction, next_snap=next_snap, setup_id=setup_id, goal=goal, program_done=program_done)
    if praise:
        body = f"{html.escape(praise)}\n\n{body}"
    return body, markup


async def _render_checkpoint(
    session: AsyncSession, a: Assignment, direction: Direction, *, next_snap: dict[str, Any] | None,
    setup_id: int | None, goal: str | None, program_done: bool = False,
) -> tuple[str, InlineKeyboardMarkup | None]:
    snap = a.level_snapshot
    goal_line = await text(session, "progress.checkpoint_goal", goal=goal) if goal else ""
    if next_snap is None:
        body = await text(
            session, "progress.direction_done", raw={"goal_line": goal_line},
            emoji=direction.emoji, direction=direction.title, old=snap["title"],
        )
        if direction.code == "nutrition":
            body += "\n\n" + NUTRITION_80_20
        if program_done:
            body += "\n\n" + await text(session, "progress.program_done")
        return body, None
    if setup_id is not None:
        setup = await session.get(Assignment, setup_id)
        if setup is not None and setup.user_id == a.user_id:
            next_snap = setup.level_snapshot
    options = next_snap.get(VARIANT_OPTIONS)
    next_title, next_task = next_snap["title"], next_snap["task_text"]
    if options:
        next_title = "выбор задания"
        next_task = f"«{options[MAIN_VARIANT]['title']}» или «{options[ALTERNATIVE_VARIANT]['title']}»"
    body = await text(
        session, "progress.checkpoint", raw={"goal_line": goal_line},
        emoji=direction.emoji, direction=direction.title, old=snap["title"], new=next_title, task=next_task,
    )
    if options:
        targets = " или ".join(freq_phrase(option, option["target_per_week"]) for option in options.values())
    else:
        targets = " или ".join(freq_phrase(next_snap, n) for n in (next_snap.get("target_choices") or [next_snap["target_per_week"]]))
    body += "\n\nДля следующего чек-поинта: 2 недели подряд на полной цели — " + targets + ". При выборе «Уже делаю это» достаточно одной успешной недели."
    if direction.code == "nutrition" and snap.get("key") == "nutrition.food_diary":
        body += "\n\n" + NUTRITION_80_20
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=await text(session, "progress.btn.setup"), callback_data=f"{CB_CARD}{setup_id}"),
    ]])
    return body, markup


# --- проверка закреплённых привычек --------------------------------------------------------------

async def render_habit_checks(
    session: AsyncSession, user_id: int, week: int
) -> tuple[str, InlineKeyboardMarkup | None] | None:
    """Одно сообщение недели: нумерованный список привычек и ряд кнопок на каждую неотвеченную."""
    rows = (await session.execute(
        select(HabitCheck, Assignment, Direction)
        .join(Assignment, Assignment.id == HabitCheck.assignment_id)
        .join(Direction, Direction.code == Assignment.direction_code)
        .where(HabitCheck.user_id == user_id, HabitCheck.program_week == week)
        .order_by(Direction.position, HabitCheck.id)
        .execution_options(populate_existing=True)
    )).all()
    if not rows:
        return None
    t = await load_texts(session, [
        "progress.habits.head", "progress.habits.item", "progress.habits.yes", "progress.habits.sometimes",
        "progress.habits.no", "progress.btn.habit_y", "progress.btn.habit_s", "progress.btn.habit_n",
    ])
    lines, keyboard = [], []
    for n, (check, a, direction) in enumerate(rows, 1):
        line = render(t["progress.habits.item"], n=n, emoji=direction.emoji, title=a.level_snapshot["title"])
        if check.answer is not None:
            line += " " + t[f"progress.habits.{check.answer}"]
        else:
            keyboard.append([
                InlineKeyboardButton(text=render(t[f"progress.btn.habit_{code}"], n=n),
                                     callback_data=f"{CB_HABIT}{check.id}:{code}")
                for code in ("y", "s", "n")
            ])
        lines.append(line)
    body = f"{t['progress.habits.head']}\n\n" + "\n".join(lines)
    if any(a.level_snapshot.get("key") == "nutrition.daily_portions" for _, a, _ in rows):
        body += "\n\n" + NUTRITION_80_20
    return body, InlineKeyboardMarkup(inline_keyboard=keyboard) if keyboard else None


# --- итог недели: реестр секций (точка расширения этапа 04) ----------------------------------------

WeekSummarySection = Callable[[AsyncSession, int, dict[str, Any]], Awaitable[str | None]]
WEEK_SUMMARY_SECTIONS: list[WeekSummarySection] = []  # этап 04 регистрирует очки и серию: (session, user_id, data) -> HTML


async def render_week_summary(
    session: AsyncSession, user_id: int, data: dict[str, Any]
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Сообщение итога недели по подготовленным данным (program_weeks.summary)."""
    week = data["week"]
    t = await load_texts(session, [
        "progress.week.title", "progress.week.line", "progress.week.note.plan_b", "progress.week.note.prev",
        "progress.week.note.holding", "progress.week.changes_head", "progress.week.habits",
        "challenges.count", "challenges.btn.open", "progress.week.stage", "progress.stage.line", "progress.stage.checkpoints",
        "progress.stage.no_checkpoints", "progress.stage.levels", "progress.stage.goals",
        "progress.week.no_directions", "progress.week.excused", "progress.week.note.excused",
    ] + [f"progress.week.change.{k}" for k in CHANGE_KEYS])
    parts = [render(t["progress.week.title"], week=week, completed=data["completed_days"], days=counted_days(data))]
    if data.get("excused_days"):
        parts.append(render(t["progress.week.excused"], n=data["excused_days"]))

    lines, changes = [], []
    for d in data["directions"]:
        notes = []
        if d["plan_b"]:
            notes.append(t["progress.week.note.plan_b"])
        if d["outcome"] == "holding":
            notes.append(t["progress.week.note.holding"])
        if d["outcome"] == "excused":
            notes.append(t["progress.week.note.excused"])
        if d.get("prev_done") is not None:
            notes.append(render(t["progress.week.note.prev"], prev=d["prev_done"]))
        lines.append(render(
            t["progress.week.line"], emoji=d["emoji"], title=d["level_title"], done=d["done"],
            per_week=d.get("goal", d["per_week"]),
            mark="➖" if d["success"] is None else "✅" if d["success"] else "▫️", raw={"note": f" · {', '.join(notes)}" if notes else ""},
        ))
        change = d.get("change")
        if change and change["type"] in CHANGE_KEYS:
            changes.append(render(
                t[f"progress.week.change.{change['type']}"], emoji=d["emoji"], old=d["level_title"],
                new=change.get("title", ""),
            ))
            if change.get("next_targets"):
                targets = " или ".join(freq_phrase({"cadence": change["next_cadence"]}, n) for n in change["next_targets"])
                changes.append("Следующий чек-поинт: 2 недели подряд на полной цели — " + targets + ".")
            if (d["code"] == "nutrition" and change["type"] == "new_level"
                    and (d.get("level_key") == "nutrition.food_diary"
                         or (not d.get("level_key") and d["level_position"] == 7))):
                changes.append(NUTRITION_80_20)
    parts.append("\n".join(lines) if lines else t["progress.week.no_directions"])
    if changes:
        parts.append(f"{t['progress.week.changes_head']}\n" + "\n".join(changes))
    if data.get("habit_checks"):
        parts.append(t["progress.week.habits"])
    for section in WEEK_SUMMARY_SECTIONS:
        extra = await section(session, user_id, data)
        if extra:
            parts.append(extra)
    challenges = data.get("challenges")
    markup = None
    if challenges:
        done = sum(c["completed"] for c in challenges)
        parts.append(render(t["challenges.count"], done=done, total=len(challenges)))
        if done < len(challenges):
            markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                text=html.unescape(t["challenges.btn.open"]), callback_data=f"{CB_CHALLENGE}{week}")]])
    stage = data.get("stage_summary")
    if stage:
        parts.append(render_stage_block(t, stage))
    return "\n\n".join(p for p in parts if p), markup


CHANGE_KEYS = (
    "new_level", "maintenance", "reconsolidated", "raise_frequency", "low_performance", "accelerated_failed",
    "plan_b_return", "setup_pending",
)


def render_stage_block(t: dict[str, str], stage: dict[str, Any]) -> str:
    """Блок итога этапа внутри итога недели (картинку и опрос делает этап 04)."""
    lines = [
        render(t["progress.stage.line"], emoji=d["emoji"], title=d["title"], done=d["done"])
        for d in stage["directions"]
    ]
    levels = [
        render(t["progress.stage.levels"], emoji=d["emoji"], title=d["title"], position=d["level_position"])
        for d in stage["directions"] if d.get("level_position")
    ]
    checkpoints = (
        render(t["progress.stage.checkpoints"], list=", ".join(c["title"] for c in stage["checkpoints"]))
        if stage["checkpoints"] else t["progress.stage.no_checkpoints"]
    )
    goals = [render(t["progress.stage.goals"], goal=g) for g in stage.get("goals", [])]
    head = render(
        t["progress.week.stage"], stage=stage["stage"], name=stage["name"], weeks=len(stage["weeks"]),
        completed=stage["completed_days"], days=counted_days(stage),
    )
    return "\n".join([head, *lines, checkpoints, *levels, *goals, STAGE_NEXT.get(stage["stage"], "")])
