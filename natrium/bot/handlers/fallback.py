"""Ответ на сообщение, которое никто не разобрал: бот не молчит. Подключается последним."""

from aiogram import F, Router
from aiogram.enums import ContentType
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot.handlers.navigation import entry_screen, repeated_album_item
from natrium.bot.miniapp import page_keyboard
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.services.access import get_access_status
from natrium.services.texts import text
from natrium.services.users import get_profile

# Только то, что прислал человек. Служебные сообщения (закрепление, таймер удаления, разрешение писать,
# web_app_data и прочие) остаются без ответа.
HUMAN_CONTENT = frozenset({
    ContentType.TEXT, ContentType.STICKER, ContentType.VOICE, ContentType.VIDEO, ContentType.VIDEO_NOTE,
    ContentType.AUDIO, ContentType.DOCUMENT, ContentType.ANIMATION, ContentType.PHOTO, ContentType.LIVE_PHOTO,
    ContentType.PAID_MEDIA, ContentType.CONTACT, ContentType.LOCATION, ContentType.VENUE, ContentType.POLL,
    ContentType.DICE, ContentType.GAME, ContentType.STORY, ContentType.CHECKLIST,
})


async def on_unhandled(
    message: Message, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
    state: FSMContext,
) -> None:
    if await repeated_album_item(message, state):
        return
    profile = await get_profile(session, db_user.id)
    status = await get_access_status(session, db_user.id, now=clock.now())
    if status.is_active and profile is not None and profile.onboarding_completed_at is not None:
        body, markup = await text(session, "bot.fallback"), page_keyboard(settings.diary_url, "home")
    else:
        body, markup = await entry_screen("home", session, db_user.id, profile, status, settings)
    await session.commit()  # соединение с базой не ждёт ответа Telegram
    await message.answer(body, reply_markup=markup)


def make_router() -> Router:
    router = Router(name="fallback")
    router.message.register(on_unhandled, F.content_type.in_(HUMAN_CONTENT))
    return router
