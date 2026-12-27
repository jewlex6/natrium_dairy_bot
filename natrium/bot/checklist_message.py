"""Сообщение чек-листа из текущего состояния БД (текст из bot_texts + клавиатура).

Правки одного сообщения идут строго по одной: Telegram не гарантирует порядок, и опоздавшая правка
вернула бы в чат старый вид. Состояние читается из базы перед каждой правкой.
"""

import asyncio
import logging
from datetime import datetime

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.telegram_io import SendGate, edit_text
from natrium.bot.checklist_view import VIEW_TEXT_KEYS, checklist_keyboard, render_checklist_text
from natrium.clock import Clock
from natrium.models import Checklist
from natrium.runtime_health import record_tick_error
from natrium.services.checklists import load_snapshot
from natrium.services.texts import load_texts
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)

RETRY_SPACING = 0.05  # отложенные правки идут не чаще 20 в секунду, иначе они снова упрутся в общий лимит

_editing: dict[tuple[int, int], bool] = {}  # (чат, сообщение), которое правится сейчас; True — перечитать базу
_delayed: set[tuple[int, int | None]] = set()  # (чек-лист, сообщение), правка которых ждёт retry_after
_tasks: set[asyncio.Task[None]] = set()


async def build_message(
    session: AsyncSession, checklist_id: int, *, now: datetime
) -> tuple[str, InlineKeyboardMarkup | None] | None:
    """Всегда рисуется заново из БД: так отправка, перерисовка и повторное открытие дают одно и то же."""
    snap = await load_snapshot(session, checklist_id, now=now)
    if snap is None:
        return None
    texts = await load_texts(session, VIEW_TEXT_KEYS)
    return render_checklist_text(snap, texts), checklist_keyboard(snap, texts)


async def redraw_checklist(
    bot: Bot, session: AsyncSession, checklist_id: int, now: datetime, *, message_id: int | None = None,
    gate: SendGate | None = None,
) -> int | None:
    """Показать в сообщении чек-листа состояние из БД (best effort, после commit).

    message_id — сообщение, на котором нажали кнопку; без него берётся последнее отправленное.
    Возвращает retry_after, если Telegram просит подождать. На время запроса соединение с базой свободно.
    """
    cl = await session.get(Checklist, checklist_id, populate_existing=True)
    target = message_id if message_id is not None or cl is None else cl.message_id
    await session.commit()
    if cl is None or target is None:
        return None
    key = (cl.chat_id, target)
    if key in _editing:
        _editing[key] = True  # идущая правка увидит изменения: после ответа Telegram она перечитает базу
        return None
    _editing[key] = True
    try:
        while _editing[key]:
            _editing[key] = False
            built = await build_message(session, checklist_id, now=now)
            await session.commit()
            if built is None:
                break
            outcome = await edit_text(bot, *key, *built)
            if gate is not None:
                gate.note(outcome.kind)
            if outcome.kind == "retry_after":
                return outcome.retry_after
    finally:
        del _editing[key]
    return None


async def show_checklist(
    bot: Bot, session_factory: async_sessionmaker[AsyncSession], checklist_id: int, clock: Clock,
    *, message_id: int | None = None, gate: SendGate | None = None,
) -> None:
    """Перерисовка в процессе бота. После retry_after правка повторяется в фоне и не задерживает обработчик.

    Сбой не выходит наружу: после перерисовки ещё уходят итог дня и очередь сообщений ученика.
    """
    key = (checklist_id, message_id)
    if key in _delayed:
        return  # отложенная правка сама прочитает свежее состояние
    try:
        async with session_factory() as session:
            delay = await redraw_checklist(
                bot, session, checklist_id, clock.now(), message_id=message_id, gate=gate)
    except Exception as error:  # noqa: BLE001
        record_tick_error()
        log.error("Не удалось перерисовать чек-лист: %s", describe_error(error))
        return
    if delay is None or key in _delayed:
        return
    pause = delay + len(_delayed) * RETRY_SPACING
    _delayed.add(key)
    task = asyncio.create_task(_show_later(bot, session_factory, checklist_id, clock, message_id, pause))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _show_later(
    bot: Bot, session_factory: async_sessionmaker[AsyncSession], checklist_id: int, clock: Clock,
    message_id: int | None, pause: float,
) -> None:
    try:
        await asyncio.sleep(pause)
    finally:
        _delayed.discard((checklist_id, message_id))
    await show_checklist(bot, session_factory, checklist_id, clock, message_id=message_id)


async def stop_redraws() -> None:
    """Остановка бота: отложенные правки не должны пережить сессию Telegram."""
    tasks = list(_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
