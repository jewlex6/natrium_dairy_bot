"""Общий обработчик текста по user_profiles.awaiting_input. Роутер подключается ПОСЛЕДНИМ.

Команды и кнопки reply-меню обрабатываются своими роутерами раньше; здесь они исключены фильтром,
чтобы не быть принятыми за ответ (например, «⚙️ Настройки» в качестве времени).
"""

from aiogram import Bot, F, Router
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot.handlers import onboarding, settings as settings_handlers
from natrium.bot.middlewares import NAVIGATION_BUTTONS
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser

async def on_text(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    ctx = await onboarding.make_ctx(bot, session, db_user, message.chat.id, clock, settings, lock=True)
    ctx.user_message_id = message.message_id
    awaiting, raw = ctx.profile.awaiting_input, message.text or ""
    if not awaiting:
        return
    if awaiting == "timezone":
        await onboarding.apply_timezone_text(ctx, raw)
    elif awaiting == "checklist_time":
        await onboarding.apply_time_text(ctx, raw)
    elif awaiting in ("goal_long", "goal_short"):
        await onboarding.apply_goal_text(ctx, raw)
    elif awaiting.startswith("param:"):
        await onboarding.apply_param_text(ctx, raw, awaiting)
    elif awaiting.startswith("settings:"):
        await settings_handlers.handle_text(ctx, raw, awaiting)


def make_router() -> Router:
    router = Router(name="text_input")
    router.message.register(on_text, F.text, ~F.text.startswith("/"), ~F.text.in_(NAVIGATION_BUTTONS))
    return router
