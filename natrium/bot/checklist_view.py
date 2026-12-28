"""Сборка текста и клавиатуры чек-листа и итога дня. Чистые функции: без БД и без Telegram."""

import html

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from natrium.services.checklists import ChecklistSnapshot, LineSnapshot
from natrium.services.schedule import EVENING
from natrium.services.texts import format_report_date, render
from natrium.services.workouts import WORKOUT_LABELS

VIEW_TEXT_KEYS = [
    "checklist.title.morning", "checklist.title.evening", "checklist.closed", "checklist.excused",
    "checklist.nothing_left", "challenges.count", "challenges.btn.open",
]
CB_LINE = "cl:"  # cl:<line_id>:<d|n|p|f|e|w>
CB_OPEN = "cl:open:"  # cl:open:<checklist_id>

# Раскладка кнопок строки: ряды из (код действия, подпись)
LINE_BUTTONS = {
    "daily": ((("d", "✅ Сделано"), ("n", "➖ Не сегодня")),),
    "weekly_planned": ((("d", "✅ Сделано"), ("f", "➖ Не получилось")), (("p", "↪️ Перенести на завтра"),)),
    "weekly_offplan": ((("e", "✅ Уже сделано"),),),
}
ANSWER_SUFFIX = {
    "not_today": "➖ не сегодня",
    "postponed": "↪️ перенесено на завтра",
    "failed": "➖ не получилось",
    "missed": "⬜ не отмечено",
}


def _points_suffix(line: LineSnapshot) -> str:
    """Очки за отметку «сделано»: « +10» / « +20» (по points_ledger строки)."""
    return f" +{line.points}" if line.points else ""


def render_line(line: LineSnapshot) -> str:
    head = f"{line.emoji} {html.escape(line.direction_title)} · {line.text}"
    if line.workout_type:
        head += f" · {WORKOUT_LABELS[line.workout_type]}"
    progress = f"\n{line.workout_progress}" if line.workout_progress else ""
    if line.answer is None:
        prompt = ""
        if line.diary_prompt:
            prompt = "\n" + html.escape(line.diary_prompt) + "\nФото — прямо в чат, текст — /food, дневник — /diary."
        return f"{head} · {line.week_done} из {line.week_target} на неделе{progress}{prompt}"
    if line.answer == "done":
        if line.week_done >= line.week_target:
            tail = f"{line.week_done} из {line.week_target} · цель недели ✅"
        else:
            tail = f"{line.week_done} из {line.week_target} ✅"
        return f"{head} · {tail}{_points_suffix(line)}{progress}"
    return f"{head} · {ANSWER_SUFFIX[line.answer]}{progress}"


def checklist_title(snap: ChecklistSnapshot, texts: dict[str, str]) -> str:
    key = "checklist.title.evening" if snap.mode == EVENING else "checklist.title.morning"
    return render(texts[key], date=format_report_date(snap.report_date))


def render_checklist_text(snap: ChecklistSnapshot, texts: dict[str, str]) -> str:
    parts = [checklist_title(snap, texts), "\n".join(render_line(line) for line in snap.lines)]
    # Строки убраны после выдачи (цель недели выполнена). Первый день недели с челленджами выдаётся и без строк.
    if not snap.lines and not (snap.week_day == 1 and snap.challenges):
        parts.append(texts["checklist.nothing_left"])
    if snap.challenges:
        done = sum(c.completed for c in snap.challenges)
        parts.append(render(texts["challenges.count"], done=done, total=len(snap.challenges)))
    if snap.closed:
        parts.append(texts["checklist.closed"])
        if snap.excused:
            parts.append(texts["checklist.excused"])
    return "\n\n".join(p for p in parts if p)


def checklist_keyboard(snap: ChecklistSnapshot, texts: dict[str, str]) -> InlineKeyboardMarkup | None:
    """Ряды на каждую неотвеченную строку (у плановой недельной два); закрытый чек-лист — без клавиатуры."""
    if snap.closed:
        return None
    rows = [
        [
            InlineKeyboardButton(text=f"{line.emoji} Выбрать тип тренировки", callback_data=f"{CB_LINE}{line.line_id}:w")
            if line.typed_workout and code in ("d", "e")
            else InlineKeyboardButton(text=f"{line.emoji} {label}", callback_data=f"{CB_LINE}{line.line_id}:{code}")
            for code, label in row
        ]
        for line in snap.lines
        if line.answer is None
        for row in LINE_BUTTONS[line.kind]
    ]
    if snap.challenges:
        rows.append([InlineKeyboardButton(
            text=html.unescape(texts["challenges.btn.open"]), callback_data=f"mc:{snap.program_week}")])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def workout_keyboard(line_id: int, token: str, workout_type: str | None) -> InlineKeyboardMarkup:
    prefix = f"cw:{line_id}:{token}"
    if workout_type is None:
        rows = [
            [InlineKeyboardButton(text=WORKOUT_LABELS[kind], callback_data=f"{prefix}:{code}")]
            for code, kind in (("s", "strength"), ("o", "other"))
        ]
    else:
        rows = [[InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"{prefix}:y")]]
    return InlineKeyboardMarkup(inline_keyboard=[
        *rows, [InlineKeyboardButton(text="Отмена", callback_data=f"{prefix}:x")],
    ])


def reminder_keyboard(checklist_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Открыть чек-лист", callback_data=f"{CB_OPEN}{checklist_id}")],
    ])
