"""Опрос по итогам этапа: callback `sv:<survey_id>:<вопрос>:<вариант>` (логика — services/survey.py).

Порядок: сервис → commit → Telegram. Чужой или устаревший callback отвечает молча.
"""

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot.telegram_io import edit_text
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.services.survey import answer_survey
from natrium.services.texts import text

SURVEY_CB = r"^sv:\d+:[a-z0-9]+:[a-z0-9]+$"


async def on_survey(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    _, raw_id, question, option = (callback.data or "").split(":")
    result = await answer_survey(session, db_user.id, int(raw_id), question, option, clock.now(), settings)
    notice = await text(session, "survey.cb_already") if result.status == "already" else None
    await session.commit()
    if callback.message is not None and result.text:
        await edit_text(bot, callback.message.chat.id, callback.message.message_id, result.text, result.reply_markup)
    await callback.answer(notice)


def make_router() -> Router:
    router = Router(name="survey")
    router.callback_query.register(on_survey, F.data.regexp(SURVEY_CB))
    return router
