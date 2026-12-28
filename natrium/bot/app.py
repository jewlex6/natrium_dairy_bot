"""Сборка Dispatcher для личного чата программы привычек."""

from aiogram import Dispatcher, F
from aiogram.enums import ChatType
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.errors import on_error
from natrium.bot.handlers import (
    checklist, delete_data, fallback, food_journal, navigation, progress, start, survey, trainer,
)
from natrium.bot.middlewares import DbSessionMiddleware
from natrium.clock import Clock
from natrium.config import Settings


def build_dispatcher(
    session_factory: async_sessionmaker[AsyncSession], clock: Clock, settings: Settings
) -> Dispatcher:
    dp = Dispatcher()
    dp.message.filter(F.chat.type == ChatType.PRIVATE, ~F.from_user.is_bot)
    dp.edited_message.filter(F.chat.type == ChatType.PRIVATE, ~F.from_user.is_bot)
    dp.callback_query.filter(
        F.message.chat.type == ChatType.PRIVATE, ~F.from_user.is_bot,
    )
    dp.update.outer_middleware(DbSessionMiddleware(session_factory, clock, settings))
    dp.errors.register(on_error)
    dp.include_router(delete_data.make_router())
    dp.include_router(trainer.make_router())
    dp.include_router(start.make_router())
    dp.include_router(checklist.make_router())
    dp.include_router(progress.make_router())
    dp.include_router(survey.make_router())
    dp.include_router(food_journal.make_router())
    dp.include_router(navigation.make_router())
    dp.include_router(fallback.make_router())  # последним: всё, что никто не разобрал
    return dp
