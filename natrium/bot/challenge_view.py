"""Сообщение «Мини-челленджи недели»: все направления и кнопки отметки."""

import html

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.services.challenges import challenges_for_week
from natrium.services.progression_messages import CB_CHALLENGE
from natrium.services.texts import load_texts, render

KEYS = [
    "challenges.title", "challenges.row_points", "challenges.row_done", "challenges.row_none", "challenges.btn.mark",
]


async def build_challenges_message(
    session: AsyncSession, user_id: int, week: int,
) -> tuple[str, InlineKeyboardMarkup | None]:
    t = await load_texts(session, KEYS)
    parts = [render(t["challenges.title"], week=week)]
    rows = []
    for c in await challenges_for_week(session, user_id, week):
        names = {"emoji": c.emoji, "title": c.title}
        if c.text is None:
            parts.append(render(t["challenges.row_none"], **names))
            continue
        head = render(t["challenges.row_done"], **names) if c.completed else render(
            t["challenges.row_points"], points=c.points, **names)
        parts.append(f"{head}\n{html.escape(c.text)}")
        if not c.completed:
            # Подпись кнопки — обычный текст: HTML в ней Telegram не разбирает.
            label = html.unescape(render(t["challenges.btn.mark"], **names))
            rows.append([InlineKeyboardButton(text=label, callback_data=f"{CB_CHALLENGE}{week}:{c.direction}")])
    return "\n\n".join(parts), InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
