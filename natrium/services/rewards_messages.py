"""Секции наград в итоге дня и итоге недели (этап 04).

Регистрируются в `day_summary.SUMMARY_SECTIONS` и `progression_messages.WEEK_SUMMARY_SECTIONS` при импорте модуля
(его импортируют `services/progression.py` и хендлер чек-листа). Итог дня — 3–5 строк: очки, серия, чек-поинты,
новые достижения этого чек-листа; итог недели — очки и серия недели, заморозка, достижения недели.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import UserEvent
from natrium.services import day_summary, progression_messages
from natrium.services.checklists import ChecklistSnapshot
from natrium.services.rewards import (
    achievement_text,
    achievements_in_context,
    checkpoint_progress,
    get_rewards,
    points_for_checklist,
    points_for_week,
    rewards_overview,
)
from natrium.services.rewards_rules import days_word, weeks_word
from natrium.services.texts import load_texts, render

TEXT_KEYS = [
    "rewards.summary.points", "rewards.summary.streak", "rewards.summary.checkpoint", "rewards.cp.weeks",
    "rewards.cp.raise", "rewards.cp.plan_b", "rewards.week.points", "rewards.week.streak", "rewards.week.freeze",
    "rewards.week.freeze_capped",
]


async def day_rewards_section(session: AsyncSession, snap: ChecklistSnapshot) -> str | None:
    """«+N очков за день · всего M · статус», «🔥 N дней · лучшая K · ❄️ F», «До чек-поинта: …», достижения дня."""
    cl_user = await _checklist_user(session, snap.checklist_id)
    if cl_user is None:
        return None
    overview = await rewards_overview(session, cl_user)
    t = await load_texts(session, TEXT_KEYS)
    lines = [
        render(t["rewards.summary.points"], points=await points_for_checklist(session, snap.checklist_id),
               total=overview.points, status=overview.status_title),
        render(t["rewards.summary.streak"], streak=overview.streak, days=days_word(overview.streak),
               best=overview.best_streak, freezes=overview.freezes),
    ]
    parts = []
    for cp in await checkpoint_progress(session, cl_user):
        if cp.kind == "weeks":
            parts.append(render(t["rewards.cp.weeks"], emoji=cp.emoji, weeks=cp.weeks_left,
                                unit=weeks_word(cp.weeks_left)))
        elif cp.kind == "raise":
            parts.append(render(t["rewards.cp.raise"], emoji=cp.emoji, target=cp.target))
        else:
            parts.append(render(t["rewards.cp.plan_b"], emoji=cp.emoji))
    if parts:
        lines.append(render(t["rewards.summary.checkpoint"], list=" · ".join(parts)))
    for key in await achievements_in_context(session, cl_user, f"checklist:{snap.checklist_id}"):
        lines.append(await achievement_text(session, key))
    return "\n".join(lines)


async def _checklist_user(session: AsyncSession, checklist_id: int) -> int | None:
    from natrium.models import Checklist

    return await session.scalar(select(Checklist.user_id).where(Checklist.id == checklist_id))


async def week_rewards_section(session: AsyncSession, user_id: int, data: dict[str, Any]) -> str | None:
    """Очки и серия недели, заморозка за идеальную неделю, достижения недели."""
    week = data["week"]
    overview = await rewards_overview(session, user_id)
    t = await load_texts(session, TEXT_KEYS)
    lines = [
        render(t["rewards.week.points"], points=await points_for_week(session, user_id, week),
               total=overview.points, status=overview.status_title),
        render(t["rewards.week.streak"], streak=overview.streak, days=days_word(overview.streak),
               best=overview.best_streak, freezes=overview.freezes),
    ]
    freeze = await session.scalar(
        select(UserEvent).where(UserEvent.event_key == f"freeze_awarded:{user_id}:{week}")
    )
    if freeze is not None:
        key = "rewards.week.freeze_capped" if freeze.payload.get("capped") else "rewards.week.freeze"
        lines.append(render(t[key], freezes=(await get_rewards(session, user_id, lock=False)).freezes))
    for key in await achievements_in_context(session, user_id, f"week:{week}"):
        lines.append(await achievement_text(session, key))
    return "\n".join(lines)


if day_rewards_section not in day_summary.SUMMARY_SECTIONS:
    day_summary.SUMMARY_SECTIONS.append(day_rewards_section)
if week_rewards_section not in progression_messages.WEEK_SUMMARY_SECTIONS:
    progression_messages.WEEK_SUMMARY_SECTIONS.append(week_rewards_section)
