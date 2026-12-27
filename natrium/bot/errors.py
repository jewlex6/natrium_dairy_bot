"""Необработанная ошибка в обработчике апдейта: запись в журнал и короткий ответ человеку."""

import logging
from collections import deque

from aiogram import Bot
from aiogram.types import ErrorEvent
from aiogram.types.update import UpdateTypeLookupError

from natrium.bot.middlewares import is_private_update
from natrium.bot.telegram_io import answer_callback, send_text
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)

# Не из bot_texts: причиной может быть недоступная база, поэтому обработчик ошибок к ней не обращается.
CALLBACK_REPLY = "Не получилось сохранить, нажми ещё раз"
MESSAGE_REPLY = "Не получилось сохранить, отправь ещё раз"

_answered_albums: deque[tuple[int, str]] = deque(maxlen=100)


async def on_error(event: ErrorEvent, bot: Bot, internal_user_id: int | None = None) -> None:
    update = event.update
    try:
        kind = update.event_type
    except UpdateTypeLookupError:
        kind = "неизвестное событие"
    log.error(
        "Необработанная ошибка: %s, пользователь %s: %s",
        kind, internal_user_id or "—", describe_error(event.exception),
    )
    if not is_private_update(update):
        return
    if (callback := update.callback_query) is not None:
        if not callback.from_user.is_bot:
            await answer_callback(callback, CALLBACK_REPLY)
        return
    message = update.message or update.edited_message
    if message.from_user is None or message.from_user.is_bot:
        return
    if message.media_group_id:
        album = (message.chat.id, message.media_group_id)
        if album in _answered_albums:
            return
        _answered_albums.append(album)
    await send_text(bot, message.chat.id, MESSAGE_REPLY)
