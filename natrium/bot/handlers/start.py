"""Команда /start и клавиатура личного чата."""

from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot import keyboards as kb
from natrium.bot.handlers.navigation import entry_screen
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.services.access import get_access_status
from natrium.services.users import get_profile


async def cmd_start(
    message: Message, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    profile = await get_profile(session, db_user.id)
    status = await get_access_status(session, db_user.id, now=clock.now())
    if status.is_active and profile is not None and profile.onboarding_completed_at is not None:
        await session.commit()  # соединение с базой не ждёт ответа Telegram
        await message.answer(
            "Открой «Натриум» кнопкой ниже. Чек-лист можно открыть командой /checklist.",
            reply_markup=kb.habit_menu(),
        )
        return
    body, markup = await entry_screen("home", session, db_user.id, profile, status, settings)
    await session.commit()
    await message.answer(body, reply_markup=markup)


def make_router() -> Router:
    router = Router(name="start")
    router.message.register(cmd_start, CommandStart())
    return router
