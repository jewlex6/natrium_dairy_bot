"""Отправка и редактирование сообщений с классификацией результата.

Вызывать только после commit соответствующего состояния. Исключения наружу не выходят:
  * успех; редактирование «message is not modified» — тоже успех;
  * TelegramRetryAfter — сообщение точно не доставлено, можно повторить через retry_after секунд;
  * TelegramForbiddenError, остальные ответы API (BadRequest, NotFound и т. п.) — отказ без повтора (failed);
  * TelegramNetworkError, TelegramServerError, TimeoutError и прочие исключения — результат неизвестен
    (сообщение могло дойти): uncertain.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import InlineKeyboardMarkup, InputFile

from natrium.runtime_health import record_tick_error

log = logging.getLogger(__name__)

Kind = Literal["ok", "retry_after", "failed", "uncertain"]


@dataclass(frozen=True)
class Outcome:
    kind: Kind
    message_id: int | None = None
    retry_after: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.kind == "ok"


def classify(exc: BaseException) -> Outcome:
    if isinstance(exc, TelegramRetryAfter):
        return Outcome("retry_after", retry_after=int(exc.retry_after), error="TelegramRetryAfter")
    if isinstance(exc, (TelegramNetworkError, TelegramServerError, asyncio.TimeoutError)):
        record_tick_error()
        return Outcome("uncertain", error=type(exc).__name__)
    if isinstance(exc, TelegramAPIError):
        return Outcome("failed", error=type(exc).__name__)
    record_tick_error()
    return Outcome("uncertain", error="unexpected Telegram error")


async def send_text(
    bot: Bot, chat_id: int, text: str, reply_markup: InlineKeyboardMarkup | None = None, *,
    effect_id: str | None = None, plain: bool = False,
) -> Outcome:
    try:
        options = {"parse_mode": None} if plain else {}
        message = await bot.send_message(
            chat_id, text, reply_markup=reply_markup, message_effect_id=effect_id, **options,
        )
    except Exception as exc:  # noqa: BLE001 — любой сбой классифицируем
        outcome = classify(exc)
        log.warning("send_message: %s (%s)", outcome.kind, outcome.error)
        return outcome
    return Outcome("ok", message_id=message.message_id)


async def send_photo(
    bot: Bot, chat_id: int, photo: InputFile, caption: str | None = None,
    reply_markup: InlineKeyboardMarkup | None = None, *, effect_id: str | None = None,
) -> Outcome:
    """Картинка с подписью (та же классификация результата, что у send_text)."""
    try:
        message = await bot.send_photo(
            chat_id, photo, caption=caption, reply_markup=reply_markup, message_effect_id=effect_id
        )
    except Exception as exc:  # noqa: BLE001
        outcome = classify(exc)
        log.warning("send_photo: %s (%s)", outcome.kind, outcome.error)
        return outcome
    return Outcome("ok", message_id=message.message_id)


async def copy_message(
    bot: Bot, chat_id: int, from_chat_id: int | str, message_id: int, reply_markup: InlineKeyboardMarkup | None = None
) -> Outcome:
    """Копия сообщения (поста канала) без пометки «переслано». Отказ API — failed (нет прав, пост удалён)."""
    try:
        copied = await bot.copy_message(chat_id, from_chat_id, message_id, reply_markup=reply_markup)
    except Exception as exc:  # noqa: BLE001
        outcome = classify(exc)
        log.warning("copy_message: %s (%s)", outcome.kind, outcome.error)
        return outcome
    return Outcome("ok", message_id=copied.message_id)


async def edit_text(
    bot: Bot, chat_id: int, message_id: int, text: str, reply_markup: InlineKeyboardMarkup | None = None
) -> Outcome:
    """Без reply_markup клавиатура убирается."""
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return Outcome("ok", message_id=message_id)
        outcome = classify(exc)
        log.warning("edit_message_text: %s (%s)", outcome.kind, outcome.error)
        return outcome
    except Exception as exc:  # noqa: BLE001
        outcome = classify(exc)
        log.warning("edit_message_text: %s (%s)", outcome.kind, outcome.error)
        return outcome
    return Outcome("ok", message_id=message_id)


async def delete_message(bot: Bot, chat_id: int, message_id: int) -> Outcome:
    """Best-effort: сообщение пользователя могло быть уже удалено или слишком старое — это не ошибка сценария."""
    try:
        await bot.delete_message(chat_id, message_id)
    except Exception as exc:  # noqa: BLE001
        outcome = classify(exc)
        log.warning("delete_message: %s (%s)", outcome.kind, outcome.error)
        return outcome
    return Outcome("ok", message_id=message_id)


async def edit_markup(
    bot: Bot, chat_id: int, message_id: int, reply_markup: InlineKeyboardMarkup | None = None
) -> Outcome:
    """Меняет только клавиатуру сообщения (best effort; без reply_markup кнопки убираются)."""
    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return Outcome("ok", message_id=message_id)
        outcome = classify(exc)
        log.warning("edit_message_reply_markup: %s (%s)", outcome.kind, outcome.error)
        return outcome
    except Exception as exc:  # noqa: BLE001
        outcome = classify(exc)
        log.warning("edit_message_reply_markup: %s (%s)", outcome.kind, outcome.error)
        return outcome
    return Outcome("ok", message_id=message_id)
