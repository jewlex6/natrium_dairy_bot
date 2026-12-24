"""Очередь исходящих сообщений прогрессии (bot_outbox).

Сервисы только СТАВЯТ сообщения (тело и клавиатура рендерятся сразу, ref_key даёт идемпотентность),
отправляет их планировщик: захват условным UPDATE → commit → Telegram → sent / uncertain / failed.
Ночью (локально 23:00–08:00) сообщение откладывается до 08:00 по поясу пользователя.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.models import BotOutbox, TelegramUser

QUIET_FROM = time(23, 0)
QUIET_TO = time(8, 0)


def morning_not_before(now: datetime, tz: str) -> datetime:
    """Сейчас, а если у пользователя ночь ([23:00, 08:00) локально) — ближайшие 08:00 по его поясу."""
    zone = ZoneInfo(tz)
    local = now.astimezone(zone)
    if QUIET_TO <= local.time() < QUIET_FROM:
        return now
    day = local.date() + timedelta(days=1) if local.time() >= QUIET_FROM else local.date()
    return datetime.combine(day, QUIET_TO, tzinfo=zone)


def markup_to_json(markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | None) -> dict | None:
    return markup.model_dump(exclude_none=True) if markup is not None else None


def markup_from_json(data: dict | None) -> InlineKeyboardMarkup | ReplyKeyboardMarkup | None:
    if not data:
        return None
    model = ReplyKeyboardMarkup if "keyboard" in data else InlineKeyboardMarkup
    return model.model_validate(data)


async def enqueue_message(
    session: AsyncSession, *, user_id: int, kind: str, ref_key: str, body: str,
    reply_markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | None = None, not_before: datetime,
    effect_id: str | None = None, media: str | None = None, payload: dict | None = None,
) -> int | None:
    """Ставит сообщение в очередь. None — сообщение с таким ref_key уже есть (повтор безопасен).

    effect_id — эффект сообщения Telegram; media='photo' — картинка, отрисованная из payload (body — подпись);
    media='copy' — копия поста канала payload = {"chat": ..., "message_id": ...} (body — запасная ссылка).
    """
    chat_id = await session.scalar(select(TelegramUser.telegram_id).where(TelegramUser.id == user_id))
    assert chat_id is not None
    stmt = (
        insert(BotOutbox)
        .values(
            user_id=user_id, chat_id=chat_id, kind=kind, ref_key=ref_key, body=body,
            reply_markup=markup_to_json(reply_markup), not_before=not_before, state="pending",
            effect_id=effect_id, media=media, payload=payload,
        )
        .on_conflict_do_nothing(index_elements=[BotOutbox.ref_key])
        .returning(BotOutbox.id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()
