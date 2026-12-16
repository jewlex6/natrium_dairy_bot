"""Bot API client shared by polling and Mini App notifications."""

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode

from natrium.config import Settings


def make_bot(settings: Settings, *, timeout: float = 60) -> Bot:
    assert settings.bot_token is not None
    if settings.telegram_api_base:
        api = TelegramAPIServer.from_base(settings.telegram_api_base)
        session = AiohttpSession(api=api, timeout=timeout)
    else:
        session = AiohttpSession(timeout=timeout)
    return Bot(
        settings.bot_token.get_secret_value(),
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )
