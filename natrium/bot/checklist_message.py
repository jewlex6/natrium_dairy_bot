"""Сообщение чек-листа из текущего состояния БД (текст из bot_texts + клавиатура)."""

from datetime import datetime

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot.telegram_io import edit_text
from natrium.bot.checklist_view import VIEW_TEXT_KEYS, checklist_keyboard, render_checklist_text
from natrium.models import Checklist
from natrium.services.checklists import load_snapshot
from natrium.services.texts import load_texts


async def build_message(
    session: AsyncSession, checklist_id: int, *, now: datetime
) -> tuple[str, InlineKeyboardMarkup | None] | None:
    """Всегда рисуется заново из БД: так отправка, перерисовка и повторное открытие дают одно и то же."""
    snap = await load_snapshot(session, checklist_id, now=now)
    if snap is None:
        return None
    texts = await load_texts(session, VIEW_TEXT_KEYS)
    return render_checklist_text(snap, texts), checklist_keyboard(snap, texts)


async def redraw_checklist(bot: Bot, session: AsyncSession, checklist_id: int, now: datetime) -> None:
    """Перерисовать сообщение чек-листа по его message_id (best effort, после commit)."""
    cl = await session.get(Checklist, checklist_id, populate_existing=True)
    if cl is None or cl.message_id is None:
        return
    built = await build_message(session, checklist_id, now=now)
    if built is not None:
        await edit_text(bot, cl.chat_id, cl.message_id, *built)
