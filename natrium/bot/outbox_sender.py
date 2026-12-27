"""Отправка одного сообщения очереди bot_outbox. Общая для планировщика и хендлеров.

Захват — условный UPDATE pending → sending (параллельный вызов получит 0 строк и ничего не отправит), commit,
отправка в Telegram, затем sent / uncertain / failed.

СТРАТЕГИЯ ВОССТАНОВЛЕНИЯ (вечерний отчёт питания — исключение: всё, кроме retry_after, не повторяется)
  * retry_after и not_sent (запрос точно не ушёл) → снова pending, попытка не тратится.
  * uncertain повторяется только для RETRY_UNCERTAIN_KINDS, всего до 4 отправок (паузы 1, 5, 15 минут):
    дубль итога безопаснее пропажи, а ответ на предложение принимается один раз. Остальное — at-most-once.
  * Порядок: пока сообщение ждёт повтора, следующие сообщения того же ученика не уходят.
  * Задержанное сбоем до ночи ждёт 08:00 ученика. Пометки в last_error: «held:» — ждёт утра (следующие не
    держит), «night:» — сбой случился уже ночью, значит сообщение ночное и повторяется без ожидания.

Этап 04: эффект сообщения (при отказе BadRequest — одна повторная отправка без эффекта), картинка (media='photo'),
копия поста канала (media='copy', при отказе — текст body со ссылкой).
"""

import html
import logging
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.types import BufferedInputFile
from sqlalchemy import and_, case, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from natrium.bot.checklist_message import show_checklist
from natrium.bot.content_delivery import copy_source_chat
from natrium.bot.miniapp import with_task_links
from natrium.bot.telegram_io import RATE_LIMITED, Outcome, SendGate, copy_message, send_photo, send_text
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import AccessPeriod, BotOutbox, TelegramUser, UserProfile
from natrium.services.access import access_is_active
from natrium.services.content import link
from natrium.services.content_links import CHANNEL_HANDLE, MAX_POST_ID
from natrium.services.nutrition.report_delivery import REPORT_KIND, check_report_delivery
from natrium.services.progression_outbox import markup_from_json, morning_not_before
from natrium.services.service_state import outage_between

from natrium.runtime_health import record_tick_error
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)
CONTENT_KINDS = ("content", "content_post")
WEB_ONLY_KINDS = (*CONTENT_KINDS, REPORT_KIND)
# Результат недели и важные решения: итог недели и этапа, предложения, чек-поинт, привычки, открытие и пауза доступа,
# незасчитанные из-за сбоя дни.
RETRY_UNCERTAIN_KINDS = (
    "week_summary", "stage_image", "offer", "checkpoint", "habit_checks", "access", "excused_days",
)
UNCERTAIN_PAUSES = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
NOT_SENT_PAUSE = timedelta(minutes=1)
HELD = "held:"
NIGHT = "night:"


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
    except Exception as error:  # noqa: BLE001 — сбой рендера не должен ломать очередь: уйдёт текст
        record_tick_error()
        log.error("Не отрисована картинка итога этапа (сообщение очереди): %s", describe_error(error))
        return Outcome("failed", error="render failed")
    return await send_photo(bot, row.chat_id, BufferedInputFile(png, "stage.png"), row.body, markup,
                            effect_id=effect_id)


def _earlier_waits(now: datetime):
    """Перед этим сообщением есть другое того же ученика, ждущее повтора."""
    earlier = aliased(BotOutbox)
    return exists().where(
        earlier.user_id == BotOutbox.user_id, earlier.id < BotOutbox.id, earlier.state == "pending",
        earlier.kind.not_in(WEB_ONLY_KINDS), earlier.not_before > now,
        earlier.last_error.is_not(None), earlier.last_error.not_like(f"{HELD}%"),
    )


async def _hold_until_morning(
    session: AsyncSession, outbox_id: int, now: datetime, settings: Settings | None,
) -> tuple[bool, bool]:
    """(отложено до утра, у ученика сейчас ночь). Ждёт только задержанное сбоем; демо не ждёт."""
    row = (await session.execute(
        select(BotOutbox.not_before, BotOutbox.last_error, TelegramUser.is_demo, UserProfile.timezone)
        .join(TelegramUser, TelegramUser.id == BotOutbox.user_id)
        .outerjoin(UserProfile, UserProfile.user_id == BotOutbox.user_id)
        .where(BotOutbox.id == outbox_id, BotOutbox.state == "pending", BotOutbox.not_before <= now)
    )).one_or_none()
    if row is None:
        return False, False
    tz = row.timezone or (settings.default_timezone if settings else "Europe/Moscow")
    morning = morning_not_before(now, tz)
    night = morning > now
    error = row.last_error
    if not night or row.is_demo or (error or "").startswith(NIGHT):
        return False, night
    failed = error is not None and not error.endswith(RATE_LIMITED)
    if not failed and not await session.scalar(select(outage_between(row.not_before, now))):
        return False, night
    if error is not None and not error.startswith(HELD):
        error = HELD + error
    await session.execute(
        update(BotOutbox).where(BotOutbox.id == outbox_id, BotOutbox.state == "pending")
        .values(not_before=morning, last_error=error)
    )
    await session.commit()
    return True, night


def _after_send(row, outcome: Outcome, now: datetime, night: bool) -> dict:
    """Новое состояние сообщения по результату отправки."""
    if outcome.kind == "ok":
        return dict(state="sent", sent_at=now, message_id=outcome.message_id, last_error=None)
    if outcome.kind == "failed":
        return dict(state="failed", last_error=outcome.error)
    error = NIGHT + outcome.error if night else outcome.error
    unspent = dict(state="pending", attempts=BotOutbox.attempts - 1, last_error=error)
    if outcome.kind == "retry_after":
        return dict(unspent, not_before=now + timedelta(seconds=outcome.retry_after))
    if row.kind != REPORT_KIND:
        if outcome.kind == "not_sent":
            return dict(unspent, not_before=now + NOT_SENT_PAUSE)
        if row.kind in RETRY_UNCERTAIN_KINDS and row.attempts <= len(UNCERTAIN_PAUSES):
            return dict(state="pending", not_before=now + UNCERTAIN_PAUSES[row.attempts - 1], last_error=error)
    return dict(state="uncertain", last_error=outcome.error)


async def send_outbox_message(
    bot: Bot, session_factory: async_sessionmaker[AsyncSession], clock: Clock, outbox_id: int,
    *, report_user_id: int | None = None, settings: Settings | None = None, habits_only: bool = False,
    gate: SendGate | None = None,
) -> bool:
    """False — сообщение ждёт повтора, остальные сообщения пользователя пока не шлём."""
    night = False
    async with session_factory() as s:
        if report_user_id is None:
            held, night = await _hold_until_morning(s, outbox_id, clock.now(), settings)
            if held:
                return True
        pending = update(BotOutbox).where(BotOutbox.id == outbox_id, BotOutbox.state == "pending")
        values = {"state": "sending", "attempts": BotOutbox.attempts + 1}
        if habits_only:
            pending = pending.where(BotOutbox.kind.not_in(WEB_ONLY_KINDS))
        if report_user_id is None:
            now = clock.now()
            pending = pending.where(BotOutbox.kind != REPORT_KIND, BotOutbox.not_before <= now, ~_earlier_waits(now))
            active = exists().where(AccessPeriod.user_id == BotOutbox.user_id, access_is_active(now))
            # Карточки требуют доступа. Итоги и награды за уже выполненные действия уходят как раньше.
            blocked = and_(BotOutbox.kind.in_(CONTENT_KINDS), ~active)
            values = {
                "state": case((blocked, "failed"), else_="sending"),
                "attempts": BotOutbox.attempts + 1,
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
                       BotOutbox.media, BotOutbox.payload, BotOutbox.state,
                       BotOutbox.attempts)
        )).one_or_none()
        await s.commit()
    if row is None or row.state != "sending":
        return True  # захвачено другим процессом, отложено или отменено
    outcome = await _deliver(bot, row, settings)
    if gate is not None:
        gate.note(outcome.kind)
    values = _after_send(row, outcome, clock.now(), night)
    async with session_factory() as s:
        await s.execute(
            update(BotOutbox).where(BotOutbox.id == outbox_id, BotOutbox.state == "sending").values(**values)
        )
        await s.commit()
    if outcome.ok and isinstance(row.payload, dict):
        # Постановщик без бота (админка) просит перерисовать уже доставленные чек-листы.
        for checklist_id in row.payload.get("redraw_checklist_ids", ()):
            await show_checklist(bot, session_factory, checklist_id, clock, gate=gate)
    return values["state"] != "pending"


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
    except Exception as error:  # noqa: BLE001
        record_tick_error()
        log.error("Сбой отправки очереди: %s", describe_error(error))
