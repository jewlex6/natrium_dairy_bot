"""Фоновый исполнитель вечерних отчётов, отдельный от выдачи чек-листов."""

import asyncio
import logging

from aiogram import Bot
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.outbox_sender import send_outbox_message
from natrium.clock import Clock
from natrium.models import AccessPeriod, BotOutbox, NutritionReportSettings, UserProfile
from natrium.services.access import access_is_active
from natrium.services.nutrition.report_delivery import REPORT_KIND, due_day, prepare_report, report_ref

from natrium.runtime_health import record_tick_error
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)
PAGE_SIZE = 100
BATCH_SIZE = 20
SEND_INTERVAL = 0.25


class ReportScheduler:
    def __init__(self, bot: Bot, session_factory: async_sessionmaker[AsyncSession], clock: Clock) -> None:
        self.bot = bot
        self.session_factory = session_factory
        self.clock = clock

    async def tick(self) -> None:
        await self._prepare()
        await self._send_pending()

    async def _prepare(self) -> None:
        after = 0
        prepared = 0
        now = self.clock.now()
        while prepared < BATCH_SIZE:
            async with self.session_factory() as session:
                page = (await session.execute(
                    select(NutritionReportSettings, UserProfile)
                    .join(UserProfile, UserProfile.user_id == NutritionReportSettings.user_id)
                    .where(
                        NutritionReportSettings.enabled.is_(True), NutritionReportSettings.user_id > after,
                        exists().where(AccessPeriod.user_id == NutritionReportSettings.user_id, access_is_active(now)),
                    )
                    .order_by(NutritionReportSettings.user_id)
                    .limit(PAGE_SIZE),
                )).all()
                if not page:
                    return
                after = page[-1][0].user_id
                candidates = {}
                for settings, profile in page:
                    day = due_day(settings, profile, now)
                    if day is not None:
                        candidates[report_ref(settings.user_id, day)] = settings.user_id
                existing = set()
                if candidates:
                    existing = set(await session.scalars(
                        select(BotOutbox.ref_key).where(BotOutbox.ref_key.in_(candidates)),
                    ))

            for ref, user_id in candidates.items():
                if ref in existing:
                    continue
                try:
                    async with self.session_factory.begin() as session:
                        outbox_id = await prepare_report(session, user_id, self.clock)
                    if outbox_id is not None:
                        prepared += 1
                except Exception as error:
                    record_tick_error()
                    log.error("Не подготовлен вечерний отчёт: %s", describe_error(error))
                if prepared >= BATCH_SIZE:
                    return
            if len(page) < PAGE_SIZE:
                return

    async def _send_pending(self) -> None:
        async with self.session_factory() as session:
            rows = (await session.execute(
                select(BotOutbox.id, BotOutbox.user_id)
                .where(
                    BotOutbox.kind == REPORT_KIND, BotOutbox.state == "pending",
                    BotOutbox.not_before <= self.clock.now(),
                )
                .order_by(BotOutbox.not_before, BotOutbox.id)
                .limit(BATCH_SIZE),
            )).all()
        for outbox_id, user_id in rows:
            try:
                if not await send_outbox_message(
                    self.bot, self.session_factory, self.clock, outbox_id, report_user_id=user_id,
                ):
                    break
            except Exception as error:
                record_tick_error()
                log.error("Сбой отправки вечернего отчёта: %s", describe_error(error))
            await asyncio.sleep(SEND_INTERVAL)
