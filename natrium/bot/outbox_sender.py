"""Отправка одного сообщения очереди bot_outbox (at-most-once). Общая для планировщика и хендлеров.

Захват — условный UPDATE pending → sending (параллельный вызов получит 0 строк и ничего не отправит), commit,
отправка в Telegram, затем sent / uncertain / failed; retry_after возвращает сообщение в pending.

Этап 04: эффект сообщения (при отказе BadRequest — одна повторная отправка без эффекта), картинка (media='photo'),
копия поста канала (media='copy', при отказе — текст body со ссылкой). Результат uncertain не повторяется.
"""

import html
import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.types import BufferedInputFile
from sqlalchemy import and_, case, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.checklist_message import redraw_checklist
from natrium.bot.content_delivery import copy_source_chat
from natrium.bot.miniapp import with_task_links
from natrium.bot.telegram_io import Outcome, copy_message, send_photo, send_text
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import AccessPeriod, BotOutbox
from natrium.services.content import link
from natrium.services.content_links import CHANNEL_HANDLE, MAX_POST_ID
from natrium.services.nutrition.report_delivery import REPORT_KIND, check_report_delivery
from natrium.services.progression_outbox import markup_from_json

from natrium.runtime_health import record_tick_error

log = logging.getLogger(__name__)
CONTENT_KINDS = ("content", "content_post")
WEB_ONLY_KINDS = (*CONTENT_KINDS, REPORT_KIND)


def _effect_rejected(outcome: Outcome) -> bool:
    return outcome.kind == "failed" and (outcome.error or "").startswith("TelegramBadRequest")


async def _deliver(bot: Bot, row, settings: Settings | None = None) -> Outcome:
    if row.kind == REPORT_KIND:
        return await send_text(bot, row.chat_id, row.body, plain=True)
    markup = markup_from_json(row.reply_markup)
    if settings is not None:
        markup = with_task_links(markup, settings.diary_url)
    if row.media == "photo":
        outcome = await _send_photo(bot, row, markup, row.effect_id)
        if _effect_rejected(outcome) and row.effect_id:
            outcome = await _send_photo(bot, row, markup, None)
        if outcome.kind != "failed":
            return outcome
        return await send_text(bot, row.chat_id, row.body, markup)  # запасной вариант: подпись без картинки
    if row.media == "copy":
        payload = row.payload if isinstance(row.payload, dict) else {}
        chat, message_id = payload.get("chat"), payload.get("message_id")
        if not (isinstance(chat, str) and CHANNEL_HANDLE.fullmatch(chat)
                and type(message_id) is int and 0 < message_id <= MAX_POST_ID):
            return await send_text(bot, row.chat_id, "Материал сейчас недоступен.")
        if (source_id := await copy_source_chat(bot, settings, chat)) is not None:
            outcome = await copy_message(bot, row.chat_id, source_id, message_id, markup)
            if outcome.kind != "failed":
                return outcome
        title = payload.get("title")
        label = title[:300] if isinstance(title, str) and title.strip() else "Открыть пост"
        fallback = "📎 " + link(label, f"https://t.me/{chat[1:]}/{message_id}")
        if isinstance(body := payload.get("body"), str) and body.strip():
            fallback += "\n" + html.escape(body[:3500])
        return await send_text(bot, row.chat_id, fallback)
    outcome = await send_text(bot, row.chat_id, row.body, markup, effect_id=row.effect_id)
    if _effect_rejected(outcome) and row.effect_id:
        outcome = await send_text(bot, row.chat_id, row.body, markup)
    return outcome


async def _send_photo(bot: Bot, row, markup, effect_id: str | None) -> Outcome:
    from natrium.services.stage_image import render_stage_image  # Pillow нужен только для картинок

    try:
        png = render_stage_image(row.payload or {})
    except Exception:  # noqa: BLE001 — сбой рендера не должен ломать очередь: уйдёт текст
        record_tick_error()
        log.error("Не отрисована картинка итога этапа (сообщение очереди)")
        return Outcome("failed", error="render failed")
    return await send_photo(bot, row.chat_id, BufferedInputFile(png, "stage.png"), row.body, markup,
                            effect_id=effect_id)


async def send_outbox_message(
    bot: Bot, session_factory: async_sessionmaker[AsyncSession], clock: Clock, outbox_id: int,
    *, report_user_id: int | None = None, settings: Settings | None = None, habits_only: bool = False,
) -> bool:
    """False — Telegram просил подождать (retry_after), остальные сообщения пользователя пока не шлём."""
    async with session_factory() as s:
        pending = update(BotOutbox).where(BotOutbox.id == outbox_id, BotOutbox.state == "pending")
        values = {"state": "sending"}
        if habits_only:
            pending = pending.where(BotOutbox.kind.not_in(WEB_ONLY_KINDS))
        if report_user_id is None:
            now = clock.now()
            pending = pending.where(BotOutbox.kind != REPORT_KIND, BotOutbox.not_before <= now)
            active = exists().where(
                AccessPeriod.user_id == BotOutbox.user_id,
                AccessPeriod.starts_at <= now, AccessPeriod.ends_at > now,
            )
            # Карточки требуют доступа. Итоги и награды за уже выполненные действия уходят как раньше.
            blocked = and_(BotOutbox.kind.in_(CONTENT_KINDS), ~active)
            values = {
                "state": case((blocked, "failed"), else_="sending"),
                "last_error": case((blocked, "access expired"), else_=BotOutbox.last_error),
            }
        else:
            now, is_current = await check_report_delivery(s, report_user_id, outbox_id, clock)
            pending = pending.where(
                BotOutbox.kind == REPORT_KIND, BotOutbox.user_id == report_user_id, BotOutbox.not_before <= now,
            )
            if not is_current:
                await s.execute(pending.values(state="failed", last_error="report no longer current"))
                await s.commit()
                return True
        row = (await s.execute(
            pending.values(**values)
            .returning(BotOutbox.kind, BotOutbox.chat_id, BotOutbox.body, BotOutbox.reply_markup, BotOutbox.effect_id,
                       BotOutbox.media, BotOutbox.payload, BotOutbox.state)
        )).one_or_none()
        await s.commit()
    if row is None or row.state != "sending":
        return True  # захвачено другим процессом, отложено или отменено
    outcome = await _deliver(bot, row, settings)
    finished = clock.now()
    if outcome.kind == "ok":
        values = dict(state="sent", sent_at=finished, message_id=outcome.message_id, last_error=None)
    elif outcome.kind == "retry_after":
        values = dict(state="pending", not_before=finished + timedelta(seconds=outcome.retry_after),
                      last_error=outcome.error)
    elif outcome.kind == "failed":
        values = dict(state="failed", last_error=outcome.error)
    else:
        values = dict(state="uncertain", last_error=outcome.error)  # at-most-once: не повторяем
    async with session_factory() as s:
        await s.execute(
            update(BotOutbox).where(BotOutbox.id == outbox_id, BotOutbox.state == "sending").values(**values)
        )
        await s.commit()
        if outcome.ok and isinstance(row.payload, dict):
            # Постановщик без бота (админка) просит перерисовать уже доставленные чек-листы.
            try:
                for checklist_id in row.payload.get("redraw_checklist_ids", ()):
                    await redraw_checklist(bot, s, checklist_id, finished)
            except Exception:  # noqa: BLE001 — сообщение уже отправлено, перерисовка по возможности
                record_tick_error()
                log.warning("Не удалось перерисовать чек-лист после сообщения очереди")
    return outcome.kind != "retry_after"


async def flush_user_outbox(
    bot: Bot, session_factory: async_sessionmaker[AsyncSession], clock: Clock, user_id: int,
    *, settings: Settings | None = None, habits_only: bool = False,
) -> None:
    """После действия пользователя: готовые (not_before <= now) сообщения очереди уходят сразу, по порядку id.

    Отложенное (ночное окно) и остальное отправит планировщик. Ошибки не выходят наружу.
    """
    try:
        now = clock.now()
        async with session_factory() as s:
            stmt = select(BotOutbox.id)
            if habits_only:
                stmt = stmt.where(BotOutbox.kind.not_in(WEB_ONLY_KINDS))
            if settings is None:
                # Отправку постов с проверкой текущих настроек выполнит планировщик.
                stmt = stmt.where(BotOutbox.media.is_distinct_from("copy"))
            ids = list((await s.scalars(
                stmt
                .where(
                    BotOutbox.user_id == user_id, BotOutbox.kind != REPORT_KIND,
                    BotOutbox.state == "pending", BotOutbox.not_before <= now,
                )
                .order_by(BotOutbox.id)
            )).all())
        for outbox_id in ids:
            if not await send_outbox_message(
                bot, session_factory, clock, outbox_id, settings=settings, habits_only=habits_only,
            ):
                break
    except Exception:  # noqa: BLE001
        record_tick_error()
        log.error("Сбой отправки очереди")
