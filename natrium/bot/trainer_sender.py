"""Отправка очереди уведомлений тренерам (at-most-once). Общая для планировщика и хендлера тренера.

Неизвестный результат не повторяется; точно не ушедшее (not_sent, retry_after) возвращается в pending.

Ждут без срока, пока у тренера нет диалога с ботом (telegram_id) или бот у него заблокирован (blocked_at).
"""

import logging
from datetime import timedelta

from aiogram import Bot
from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.telegram_io import SendGate, send_text
from natrium.clock import Clock
from natrium.models import Trainer, TrainerNotification
from natrium.runtime_health import record_tick_error
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)
NOT_SENT_PAUSE = timedelta(minutes=1)


def _reachable():
    return exists().where(
        Trainer.id == TrainerNotification.trainer_id, Trainer.telegram_id.is_not(None), Trainer.blocked_at.is_(None),
    )


async def flush_notifications(
    bot: Bot, session_factory: async_sessionmaker[AsyncSession], clock: Clock, *, trainer_id: int | None = None,
    gate: SendGate | None = None,
) -> None:
    """Отправляет готовые уведомления по порядку id (все или одного тренера)."""
    query = (
        select(TrainerNotification.id, TrainerNotification.trainer_id)
        .where(TrainerNotification.state == "pending", TrainerNotification.not_before <= clock.now(), _reachable())
        .order_by(TrainerNotification.id)
    )
    if trainer_id is not None:
        query = query.where(TrainerNotification.trainer_id == trainer_id)
    async with session_factory() as s:
        rows = (await s.execute(query)).all()
    paused: set[int] = set()  # retry_after и not_sent: остальные сообщения этого тренера ждут следующего прохода
    for notification_id, owner in rows:
        if gate is not None and not gate.open:
            break
        if owner in paused:
            continue
        try:
            if not await _send_one(bot, session_factory, clock, notification_id, gate):
                paused.add(owner)
        except Exception as error:
            record_tick_error()
            log.error("Сбой отправки уведомления тренеру: %s", describe_error(error))


async def _send_one(
    bot: Bot, session_factory: async_sessionmaker[AsyncSession], clock: Clock, notification_id: int,
    gate: SendGate | None,
) -> bool:
    """False — сообщение вернулось в очередь на паузу."""
    async with session_factory() as s:
        claimed = (await s.execute(
            update(TrainerNotification)
            .where(TrainerNotification.id == notification_id, TrainerNotification.state == "pending",
                   TrainerNotification.not_before <= clock.now(), _reachable())
            .values(state="sending")
            .returning(TrainerNotification.trainer_id, TrainerNotification.body)
        )).one_or_none()
        if claimed is None:
            return True  # уже отправляет другой проход, или получатель стал недоступен
        chat_id = await s.scalar(select(Trainer.telegram_id).where(Trainer.id == claimed.trainer_id))
        await s.commit()
    outcome = await send_text(bot, chat_id, claimed.body)
    if gate is not None:
        gate.note(outcome.kind)
    now = clock.now()
    if outcome.kind == "ok":
        values = dict(state="sent", sent_at=now, message_id=outcome.message_id, last_error=None)
    elif outcome.kind == "retry_after":
        values = dict(state="pending", not_before=now + timedelta(seconds=outcome.retry_after),
                      last_error=outcome.error)
    elif outcome.kind == "not_sent":
        values = dict(state="pending", not_before=now + NOT_SENT_PAUSE, last_error=outcome.error)
    elif outcome.unreachable:
        values = dict(state="pending", last_error=outcome.error)
    else:
        values = dict(state=outcome.kind, last_error=outcome.error)  # failed | uncertain
    async with session_factory() as s:
        if outcome.unreachable:
            await s.execute(update(Trainer).where(Trainer.id == claimed.trainer_id).values(blocked_at=now))
        await s.execute(
            update(TrainerNotification)
            .where(TrainerNotification.id == notification_id, TrainerNotification.state == "sending")
            .values(**values)
        )
        await s.commit()
    return outcome.kind not in ("retry_after", "not_sent")
