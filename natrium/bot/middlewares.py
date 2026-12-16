"""Сессия БД на апдейт и регистрация пользователя по Telegram ID."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Update, User
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot import keyboards as kb
from natrium.bot.handlers.delete_data import is_delete_data_update
from natrium.clock import Clock
from natrium.config import Settings
from natrium.services.users import TelegramIdentity, register_user


NAVIGATION_BUTTONS = {
    kb.BTN_CHECKLIST, kb.BTN_TASKS, kb.BTN_PATH, kb.BTN_STATS, kb.BTN_ACHIEVEMENTS,
    kb.BTN_LIBRARY, kb.BTN_SETTINGS, kb.BTN_HOW, kb.BTN_DIARY,
}


class DbSessionMiddleware(BaseMiddleware):
    """Открывает сессию на апдейт, регистрирует отправителя (upsert) и коммитит после хендлера.

    В хендлеры попадают: session, session_factory, db_user, user_created, clock, settings.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], clock: Clock, settings: Settings) -> None:
        self.session_factory = session_factory
        self.clock = clock
        self.settings = settings

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with self.session_factory() as session:
            data["session"] = session
            data["session_factory"] = self.session_factory
            data["clock"] = self.clock
            data["settings"] = self.settings
            if isinstance(event, Update) and is_delete_data_update(event):
                # Запрос удаления не прерывает текущий ввод и не обновляет имя из Telegram.
                return await handler(event, data)
            tg_user: User | None = data.get("event_from_user")
            if tg_user is not None and not tg_user.is_bot:
                db_user, created = await register_user(
                    session,
                    TelegramIdentity(
                        telegram_id=tg_user.id,
                        username=tg_user.username,
                        first_name=tg_user.first_name,
                        last_name=tg_user.last_name,
                        language_code=tg_user.language_code,
                    ),
                    now=self.clock.now(),
                    default_timezone=self.settings.default_timezone,
                )
                data["db_user"] = db_user
                data["user_created"] = created
            result = await handler(event, data)
            await session.commit()
            return result
