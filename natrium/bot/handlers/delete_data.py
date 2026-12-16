"""Команда удаления данных в личном чате."""

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.services.delete_data import request_deletion, resolve_deletion
from natrium.services.users import TelegramIdentity, register_user

COMMAND = "delete_data"
CALLBACK_PREFIX = "delete_data:"
WARNING = (
    "Если вы подтвердите удаление, настройки профиля, история привычек, цели, баллы "
    "и записи дневника питания и тренировок будут удалены безвозвратно.\n\n"
    "Сохранятся ваш Telegram ID, оплаченный доступ и технические данные для защиты от злоупотреблений. "
    "История чата в Telegram сохранится.\n\n"
    "Подтверждение действует 5 минут."
)


def is_delete_data_update(event: Update) -> bool:
    if event.callback_query:
        return (event.callback_query.data or "").startswith(CALLBACK_PREFIX)
    if event.message and event.message.text and event.message.text.startswith("/"):
        return event.message.text.split(maxsplit=1)[0].partition("@")[0] == f"/{COMMAND}"
    return False


async def _user_id(session: AsyncSession, telegram_id: int) -> int | None:
    return await session.scalar(select(TelegramUser.id).where(TelegramUser.telegram_id == telegram_id))


async def command_delete_data(message: Message, session: AsyncSession, clock: Clock, settings: Settings) -> None:
    sender = message.from_user
    if message.chat.type != ChatType.PRIVATE or sender is None or sender.is_bot or message.chat.id != sender.id:
        return
    user_id = await _user_id(session, sender.id)
    if user_id is None:
        user, _ = await register_user(
            session, TelegramIdentity(telegram_id=sender.id), now=clock.now(),
            default_timezone=settings.default_timezone,
        )
        user_id = user.id
    token = await request_deletion(session, user_id, clock)
    if token is None:
        await message.answer("Профиль недоступен. Откройте /start и повторите команду.")
        return
    await session.commit()
    await message.answer(WARNING, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Отмена", callback_data=f"{CALLBACK_PREFIX}cancel:{token}"),
        InlineKeyboardButton(text="Удалить мои данные", callback_data=f"{CALLBACK_PREFIX}confirm:{token}"),
    ]]))


async def on_delete_data(callback: CallbackQuery, session: AsyncSession, clock: Clock, settings: Settings) -> None:
    message = callback.message
    sender = callback.from_user
    if message is None or message.chat.type != ChatType.PRIVATE or message.chat.id != sender.id or sender.is_bot:
        await callback.answer("Удаление доступно только в личном чате с ботом.", show_alert=True)
        return
    action, _, token = (callback.data or "").removeprefix(CALLBACK_PREFIX).partition(":")
    user_id = await _user_id(session, sender.id)
    confirm = action == "confirm"
    if user_id is None or action not in {"confirm", "cancel"} or not await resolve_deletion(
        session, user_id, token, clock, confirm=confirm, default_timezone=settings.default_timezone,
    ):
        await session.rollback()
        await callback.answer("Запрос больше не действует. Для нового запроса отправьте /delete_data.", show_alert=True)
        return
    await session.commit()
    result = "Данные удалены. Чтобы настроить профиль заново, отправьте /start." if confirm else "Удаление отменено."
    if isinstance(message, Message):
        await callback.answer()
        await message.edit_text(result)
    else:
        await callback.answer(result, show_alert=True)


def make_router() -> Router:
    router = Router(name=COMMAND)
    router.message.register(command_delete_data, Command(COMMAND))
    router.callback_query.register(on_delete_data, F.data.startswith(CALLBACK_PREFIX))
    return router
