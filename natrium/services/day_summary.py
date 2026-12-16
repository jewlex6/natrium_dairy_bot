"""Итог дня: одно сообщение после заполнения всех обязательных строк.

ХУК ДЛЯ ЭТАПА 04: очки, серия и заморозки добавляются как дополнительные секции — зарегистрируй функцию
в SUMMARY_SECTIONS (она получает сессию, снимок чек-листа и возвращает HTML-фрагмент или None).
Строка «сделано X из Y» и прогресс недели остаются базой.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from natrium.services.checklists import ChecklistSnapshot, load_snapshot
from natrium.services.texts import format_report_date, load_texts, render

SummarySection = Callable[[AsyncSession, ChecklistSnapshot], Awaitable[str | None]]
SUMMARY_SECTIONS: list[SummarySection] = []  # сюда этап 04 добавляет очки и серию


async def build_day_summary(session: AsyncSession, checklist_id: int, *, now: datetime) -> str | None:
    snap = await load_snapshot(session, checklist_id, now=now)
    if snap is None:
        return None
    required = [line for line in snap.lines if line.required]
    done = sum(1 for line in required if line.answer == "done")
    progress = "\n".join(
        render(
            "{emoji} {title}: {done} из {target} на неделе",
            emoji=line.emoji, title=line.direction_title, done=line.week_done, target=line.week_target,
        )
        + (f" · {line.workout_progress}" if line.workout_progress else "")
        for line in snap.lines
    )
    sections = [progress] if progress else []
    for section in SUMMARY_SECTIONS:
        extra = await section(session, snap)
        if extra:
            sections.append(extra)
    template = (await load_texts(session, ["checklist.summary"]))["checklist.summary"]
    return render(
        template, date=format_report_date(snap.report_date), done=done, total=len(required),
        raw={"progress": "\n\n".join(sections)},
    ).rstrip()
