"""Проверка прав канала перед копированием поста."""

from aiogram import Bot
from aiogram.enums import ChatMemberStatus, ChatType

from natrium.config import Settings
from natrium.services.content_links import approved_post


async def copy_source_chat(bot: Bot, settings: Settings | None, chat: str) -> int | None:
    if settings is None or not approved_post(
        chat, copy_enabled=settings.channel_copy_enabled, channel=settings.content_channel,
    ):
        return None
    try:
        source = await bot.get_chat(chat)
        if source.type != ChatType.CHANNEL or source.has_protected_content:
            return None
        member = await bot.get_chat_member(source.id, bot.id)
    except Exception:  # noqa: BLE001 — при сбое остаётся текст материала
        return None
    if member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR):
        return source.id
    return None
