"""«📚 Библиотека» (этап 04, фаза B): темы, карточки уровней, материалы с пагинацией по 8.

Команда /library и кнопка меню. Доступна всем после /start (онбординг не нужен); карточки уровней — только
назначенных пользователю. Callback-и:
  lib:home | lib:t:<тема>[:<страница>] | lib:i:<материал> | lib:l:<назначение>[:why|tips|deep]
Пост одобренного канала копируется после проверки прав. Ссылка остаётся в карточке.
"""

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot import keyboards as kb
from natrium.bot import library_screens as screens
from natrium.bot import menu_screens as menu
from natrium.bot.content_delivery import copy_source_chat
from natrium.bot.telegram_io import copy_message, edit_text, send_text
from natrium.config import Settings
from natrium.models import Assignment, ContentItem, TelegramUser
from natrium.services.content import post_ref
from natrium.services.library import LEVEL_CARD_STATUSES, TOPICS
from natrium.services.texts import text

LIB_CB = r"^lib:(home|t:[a-z]+(:\d+)?|i:\d+|l:\d+(:(why|tips|deep))?)$"


async def cmd_library(message: Message, bot: Bot, session: AsyncSession) -> None:
    body, markup = await screens.build_library_home(session)
    await send_text(bot, message.chat.id, body, markup)


async def on_library(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, settings: Settings
) -> None:
    message = callback.message
    if message is None:
        await callback.answer()
        return
    parts = (callback.data or "").split(":")
    action = parts[1]
    toast: str | None = None
    built = None
    item: ContentItem | None = None
    if action == "home":
        built = await screens.build_library_home(session)
    elif action == "t":
        if parts[2] in TOPICS:
            built = await screens.build_topic(session, db_user.id, parts[2], int(parts[3]) if len(parts) > 3 else 0)
    elif action == "i":
        item = await session.get(ContentItem, int(parts[2]))
        if item is not None and item.level_id is None and item.role in ("library", "onboarding") and item.topic in TOPICS:
            built = await screens.build_item(session, item)
    elif action == "l":
        a = await session.get(Assignment, int(parts[2]))
        if (a is not None and a.user_id == db_user.id and a.status in LEVEL_CARD_STATUSES
                and a.return_of_assignment_id is None):
            code = parts[3] if len(parts) > 3 else "why"
            built = await menu.build_card_screen(
                session, a, code, settings, nav=lambda c: f"lib:l:{a.id}:{c}", back=f"lib:t:{a.direction_code}:0")
    if built is None:
        toast = await text(session, "lib.level_gone")
    else:
        edited = await edit_text(bot, message.chat.id, message.message_id, *built)
        if (edited.ok and item is not None and item.status == "ready" and item.source_type == "telegram_post"
                and (ref := post_ref(item.url)) is not None):
            if (source_id := await copy_source_chat(bot, settings, f"@{ref[0]}")) is not None:
                await copy_message(bot, message.chat.id, source_id, ref[1])
    await callback.answer(toast)


def make_router() -> Router:
    router = Router(name="library")
    router.message.register(cmd_library, Command("library"))
    router.message.register(cmd_library, F.text == kb.BTN_LIBRARY)
    router.callback_query.register(on_library, F.data.regexp(LIB_CB))
    return router
