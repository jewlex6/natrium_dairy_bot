"""Контакт администратора: ему пишут за доступом. Задаётся на странице «Пользователи»."""

import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.config import Settings
from natrium.models import ContactSettings
from natrium.services.admins import record_change

USERNAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")
PREFIX_RE = re.compile(r"^(?:(?:https?://)?t\.me/|@)", re.IGNORECASE)
# Подставляется в «напиши {contact}», когда контакт нигде не задан.
NO_CONTACT = "администратору программы"


class ContactError(ValueError):
    """Текст понятен администратору."""


async def get_admin_contact(session: AsyncSession) -> str | None:
    return await session.scalar(select(ContactSettings.admin_username).where(ContactSettings.id == 1))


async def set_admin_contact(session: AsyncSession, value: str, *, actor_id: int, now: datetime) -> str | None:
    """Пустая строка очищает. Коммит — на вызывающем."""
    name = None
    if value := (value or "").strip():
        name = PREFIX_RE.sub("", value, count=1).rstrip("/")
        if not USERNAME_RE.fullmatch(name):
            raise ContactError(
                "Некорректный username: нужны 4–32 символа (латиница, цифры, _), первый символ — буква. "
                "Можно указать @name или ссылку t.me/name."
            )
    if name == await get_admin_contact(session):
        return name
    await session.execute(
        insert(ContactSettings).values(id=1, admin_username=name)
        .on_conflict_do_update(index_elements=[ContactSettings.id], set_={"admin_username": name})
    )
    record_change(session, actor_id=actor_id, action="settings.contact", object_key="admin_contact", now=now)
    await session.flush()
    return name


async def contact_text(session: AsyncSession, settings: Settings) -> str:
    """Контакт для {contact}: из базы, иначе SUPPORT_CONTACT, иначе без ссылки."""
    if name := await get_admin_contact(session):
        return f"@{name}"
    return settings.support_contact or NO_CONTACT
