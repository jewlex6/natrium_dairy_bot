"""Действия с доступом: сделать учеником, сменить срок, убрать; сообщения бота о доступе.

Сервис не вызывает Telegram: сообщения ставятся в bot_outbox (kind=access). Коммит — на вызывающем.
"""

import logging
from datetime import datetime
from html import escape
from uuid import uuid4

from sqlalchemy import delete, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.miniapp import page_keyboard
from natrium.config import Settings
from natrium.models import AccessPeriod, BotOutbox, Checklist, UserProfile
from natrium.runtime_health import record_tick_error
from natrium.services.access import (
    AccessError, AccessStatus, access_utc, active_period, format_access_day, get_access_status, lock_user, open_period,
)
from natrium.services.admin_contact import contact_text
from natrium.services.admins import record_change
from natrium.services.progression_outbox import enqueue_message, morning_not_before
from natrium.services.texts import load_texts, render
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)
ACCESS_KIND = "access"


async def access_status_text(session: AsyncSession, status: AccessStatus, settings: Settings) -> str:
    """Что бот отвечает о доступе человека."""
    dated = status.is_active and status.ends_at is not None
    key = "access.until" if dated else f"access.{status.text_state}"
    template = (await load_texts(session, [key]))[key]
    contact = await contact_text(session, settings)
    ends_on = format_access_day(status.ends_at, settings.default_timezone) if status.ends_at else ""
    # contact_line — подстановка из текстов, отредактированных до перехода на {contact}.
    return render(template, contact=contact, ends_on=ends_on, raw={"contact_line": f"\nНапиши {escape(contact)}."})


async def _drop_pending(session: AsyncSession, user_id: int) -> int:
    """Неотправленные сообщения о доступе устарели."""
    result = await session.execute(delete(BotOutbox).where(
        BotOutbox.user_id == user_id, BotOutbox.kind == ACCESS_KIND, BotOutbox.state == "pending",
    ))
    return result.rowcount


async def _enqueue(
    session: AsyncSession, user_id: int, body: str, *, not_before: datetime, reply_markup=None,
) -> None:
    await enqueue_message(
        session, user_id=user_id, kind=ACCESS_KIND, ref_key=f"access:{user_id}:{uuid4().hex}", body=body,
        reply_markup=reply_markup, not_before=not_before,
    )


async def _enqueue_opened(
    session: AsyncSession, user_id: int, ends_at: datetime | None, *, now: datetime, settings: Settings,
) -> None:
    profile = await session.get(UserProfile, user_id, populate_existing=True)
    onboarded = profile is not None and profile.onboarding_completed_at is not None
    returned = await session.scalar(select(exists().where(Checklist.user_id == user_id)))
    key = "access.returned" if returned else "access.granted"
    texts = await load_texts(session, [key, "access.term_line"])
    body = render(texts[key])
    if ends_at is not None:
        body += "\n" + render(texts["access.term_line"], ends_on=format_access_day(ends_at, settings.default_timezone))
    await _enqueue(
        session, user_id, body, not_before=now,
        reply_markup=page_keyboard(settings.diary_url, "home" if onboarded else "onboarding"),
    )


async def _enqueue_paused(session: AsyncSession, user_id: int, *, not_before: datetime, settings: Settings) -> None:
    body = await access_status_text(session, AccessStatus("expired"), settings)
    await _enqueue(session, user_id, body, not_before=not_before)


async def _morning(session: AsyncSession, user_id: int, now: datetime, settings: Settings) -> datetime:
    """Сейчас, а ночью по поясу ученика — ближайшие 08:00."""
    profile = await session.get(UserProfile, user_id)
    return morning_not_before(now, profile.timezone if profile else settings.default_timezone)


def _check_term(ends_at: datetime | None, now: datetime) -> datetime | None:
    if ends_at is None:
        return None
    ends_at = access_utc(ends_at)
    if ends_at <= now:
        raise AccessError("Дата окончания доступа уже прошла")
    return ends_at


async def make_student(
    session: AsyncSession, user_id: int, *, now: datetime, ends_at: datetime | None, admin_id: int | None,
    settings: Settings,
) -> bool:
    """True — стал учеником; False — уже был учеником (ничего не меняем, сообщение не шлём)."""
    now = access_utc(now)
    await lock_user(session, user_id)
    ends_at = _check_term(ends_at, now)
    if await active_period(session, user_id, now) is not None:
        return False
    # Прежние окончания, которые планировщик ещё не успел обработать, теперь неактуальны.
    await session.execute(update(AccessPeriod).where(
        AccessPeriod.user_id == user_id, AccessPeriod.ends_at <= now, AccessPeriod.expiry_notified_at.is_(None),
    ).values(expiry_notified_at=now))
    period = await open_period(session, user_id, starts_at=now, ends_at=ends_at, admin_id=admin_id)
    record_change(session, actor_id=admin_id, action="access.grant", object_key=period.id, now=now, user_id=user_id)
    await _drop_pending(session, user_id)
    await _enqueue_opened(session, user_id, ends_at, now=now, settings=settings)
    return True


async def change_term(
    session: AsyncSession, user_id: int, *, now: datetime, ends_at: datetime | None, admin_id: int | None,
    settings: Settings,
) -> None:
    now = access_utc(now)
    await lock_user(session, user_id)
    ends_at = _check_term(ends_at, now)
    period = await active_period(session, user_id, now)
    if period is None:
        raise AccessError("Этот человек сейчас не ученик: срок менять нечему")
    if period.ends_at == ends_at:
        return
    period.ends_at, period.expiry_notified_at = ends_at, None
    record_change(session, actor_id=admin_id, action="access.term", object_key=period.id, now=now, user_id=user_id)
    await session.flush()
    # Ещё не ушедшее сообщение об открытии не должно назвать прежний срок.
    if await _drop_pending(session, user_id):
        await _enqueue_opened(session, user_id, ends_at, now=now, settings=settings)


async def remove_student(
    session: AsyncSession, user_id: int, *, now: datetime, admin_id: int | None, settings: Settings,
) -> bool:
    """False — и так не ученик."""
    now = access_utc(now)
    await lock_user(session, user_id)
    period = await active_period(session, user_id, now)
    if period is None:
        return False
    period.ends_at, period.removed_at, period.removed_by_admin_id = now, now, admin_id
    record_change(session, actor_id=admin_id, action="access.remove", object_key=period.id, now=now, user_id=user_id)
    await session.flush()
    await _drop_pending(session, user_id)
    await _enqueue_paused(session, user_id, not_before=await _morning(session, user_id, now, settings),
                          settings=settings)
    return True


def _unnotified(now: datetime):
    return (
        AccessPeriod.ends_at <= now, AccessPeriod.removed_at.is_(None), AccessPeriod.expiry_notified_at.is_(None),
    )


async def notify_expired(
    session_factory: async_sessionmaker[AsyncSession], *, now: datetime, settings: Settings,
) -> None:
    """Шаг планировщика: сообщает об окончании доступа по дате, один раз на период."""
    now = access_utc(now)
    async with session_factory() as session:
        due = (await session.execute(
            select(AccessPeriod.id, AccessPeriod.user_id).where(*_unnotified(now)).order_by(AccessPeriod.id)
        )).all()
    for period_id, user_id in due:
        try:
            async with session_factory.begin() as session:
                await lock_user(session, user_id)
                # Повторная проверка под блокировкой: срок могли изменить, окончание — обработать другим тиком.
                claimed = await session.scalar(
                    update(AccessPeriod).where(AccessPeriod.id == period_id, *_unnotified(now))
                    .values(expiry_notified_at=now).returning(AccessPeriod.id)
                )
                if claimed is None or (await get_access_status(session, user_id, now=now)).is_active:
                    continue
                await _drop_pending(session, user_id)
                await _enqueue_paused(session, user_id, not_before=await _morning(session, user_id, now, settings),
                                      settings=settings)
        except Exception as error:
            record_tick_error()
            log.error("Не подготовлено сообщение об окончании доступа: %s", describe_error(error))
