"""Планировщик: закрытие по дедлайну, закрытие недель, очередь сообщений, выдача, доставка, напоминания.

Состояние живёт в PostgreSQL, процесс может упасть в любой момент. Каждая операция идёт в своей
транзакции, а вызовы Telegram — только после commit состояния, которое их оправдывает.

Шаги tick() (порядок важен):
  1. close  — чек-листы с deadline_at <= now: неотвеченные обязательные строки → missed, closed_at,
              событие checklist_closed, затем (best effort) редактирование сообщения без кнопок;
  1а. weeks  — недели, чей последний день закрыт (нет program_weeks): services/progression.close_due_weeks в
              своей транзакции на пользователя; после commit перерисовываются затронутые чек-листы;
  1б. demo   — только при settings.demo_mode: фаза 2 «Следующего дня» (выдача чек-листа демо-ученику в слот
              следующей отчётной даты) и «ночное окно» (сообщения демо-учеников не ждут 08:00); см.
              services/demo/next_day.py. Других учеников шаг не касается;
  1в. access — доступ, закончившийся по дате: сообщение «Доступ на паузе» в очередь, один раз на период
              (services/students.notify_expired); ночью оно ждёт до 08:00;
  1г. outbox — сообщения прогрессии (итог недели, предложения, чек-поинт, привычки) из bot_outbox: захват
              условным UPDATE pending → sending, commit, отправка, sent / uncertain / failed; at-most-once.
              Итоги и предложения уходят и при истёкшем доступе: это результат уже прошедшей недели;
  1д. trainers — уведомления тренерам из trainer_notifications (bot/trainer_sender.py): только тем, у кого
              есть диалог с ботом и он не заблокирован; остальные ждут без срока;
  1е. early  — запросы «Отправить сейчас» из Mini App (services/early_checklist.py), каждый ученик в своей
              транзакции: ждёт, пока закрыты прежние чек-листы и неделя, затем выдаёт следующий раньше слота;
              если условия пропали, снимает запрос и возвращает дневную попытку;
  2. issue  — для пользователей с активным доступом: алгоритм следующей отчётной даты
              (services/checklists.issue_checklist), INSERT ... ON CONFLICT DO NOTHING, строки в той же
              транзакции под блокировкой профиля;
  3. deliver — pending (и uncertain, если попыток < 3 и пауза 60 с прошла) → условный UPDATE в `sending`
              (захват; параллельный tick получит 0 строк) → commit → send_message → sent/uncertain/failed/pending;
  4. remind — одно напоминание на чек-лист по правилу 2 часа / не позже 23:00 (services/schedule).

СТРАТЕГИЯ ВОССТАНОВЛЕНИЯ
  * Чек-лист — at-least-once. Результат вызова неизвестен (сеть, 5xx, таймаут) → `uncertain`; повтор до
    3 попыток с паузой 60 с, пока не наступил дедлайн. Возможный дубль безопасен: callback-и привязаны к
    строкам, отметка идемпотентна, а открыть чек-лист можно и через меню. TelegramRetryAfter означает
    «точно не доставлено»: возвращаем в `pending` с next_attempt_at = now + retry_after, попытка не тратится.
    Forbidden и прочие отказы API → `failed` без повтора. Не доставленный к дедлайну чек-лист → `failed`.
  * Напоминание и итог дня — at-most-once. `uncertain` не повторяется: лучше пропустить мягкое сообщение,
    чем прислать дважды. Для напоминания «захват» — условный UPDATE reminder_state NULL → sending.
  * bot_outbox — at-most-once: `uncertain` не повторяется; TelegramRetryAfter возвращает сообщение в `pending`
    с not_before = now + retry_after; recover() переводит `sending` в `uncertain`.
  * trainer_notifications — at-most-once, как bot_outbox. Forbidden и «chat not found» возвращают сообщение
    в `pending` и ставят тренеру blocked_at: уйдёт после того, как тренер напишет боту.
  * Редактирование сообщения идемпотентно. После TelegramRetryAfter правка чек-листа повторяется в фоне
    (bot/checklist_message.py). При остальных ошибках повтора нет: следующая отметка или закрытие перерисуют
    сообщение заново из БД.
  * recover() при старте процесса переводит все `sending` (доставка, напоминание, итог) в `uncertain`:
    процесс упал посреди вызова и неизвестно, дошло ли сообщение. Доставка после recover() повторяется
    сразу (next_attempt_at = now), напоминание и итог — нет.
  * Повторный и параллельный tick() безопасны: выдача идемпотентна (UNIQUE user+report_date, блокировка
    профиля), захваты — условные UPDATE, закрытие перепроверяет closed_at под FOR UPDATE.
"""

import logging
from datetime import datetime, timedelta

from aiogram import Bot
from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot.checklist_message import build_message, show_checklist
from natrium.bot.checklist_view import reminder_keyboard
from natrium.bot.outbox_sender import WEB_ONLY_KINDS, send_outbox_message
from natrium.bot.telegram_io import Outcome, send_text
from natrium.bot.trainer_sender import flush_notifications
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import BotOutbox, Checklist, ProgramWeek, TrainerNotification, UserProfile, UserRewards
from natrium.services import early_checklist
from natrium.services.access import get_access_statuses
from natrium.services.checklists import close_checklist, continuous_access_start, due_checklist_ids, issue_checklist
from natrium.services.progression import close_due_weeks_detailed
from natrium.services.rewards import rebuild_rewards
from natrium.services.schedule import reminder_action
from natrium.services.students import notify_expired
from natrium.services.texts import format_report_date, text

from natrium.runtime_health import record_tick_error
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)

MAX_DELIVERY_ATTEMPTS = 3
RETRY_PAUSE = timedelta(seconds=60)


class ChecklistScheduler:
    def __init__(
        self, bot: Bot, session_factory: async_sessionmaker[AsyncSession], clock: Clock, settings: Settings
    ) -> None:
        self.bot = bot
        self.session_factory = session_factory
        self.clock = clock
        self.settings = settings

    # --- восстановление ------------------------------------------------------------------------

    async def recover(self) -> None:
        """Старт процесса: все `sending` → `uncertain` (см. стратегию в docstring модуля)."""
        now = self.clock.now()
        async with self.session_factory() as s:
            await s.execute(
                update(Checklist).where(Checklist.delivery_state == "sending")
                .values(delivery_state="uncertain", next_attempt_at=now)
            )
            await s.execute(
                update(Checklist).where(Checklist.reminder_state == "sending").values(reminder_state="uncertain")
            )
            await s.execute(
                update(Checklist).where(Checklist.summary_state == "sending").values(summary_state="uncertain")
            )
            await s.execute(
                update(BotOutbox).where(BotOutbox.state == "sending")
                .values(state="uncertain")
            )
            await s.execute(
                update(TrainerNotification).where(TrainerNotification.state == "sending").values(state="uncertain")
            )
            await s.commit()
        await self.init_rewards()

    async def init_rewards(self) -> None:
        """Тихая инициализация наград: пользователи с чек-листами, но без user_rewards (жили до этапа 04)."""
        async with self.session_factory() as s:
            ids = list((await s.scalars(
                select(Checklist.user_id).distinct()
                .where(~exists().where(UserRewards.user_id == Checklist.user_id))
                .order_by(Checklist.user_id)
            )).all())
        for user_id in ids:
            try:
                async with self.session_factory() as s:  # своя транзакция: сбой одного пользователя не мешает остальным
                    await rebuild_rewards(s, user_id, self.clock.now())
                    await s.commit()
            except Exception as error:
                record_tick_error()
                log.error("Не удалось инициализировать награды: %s", describe_error(error))

    # --- один проход -----------------------------------------------------------------------------

    async def tick(self) -> bool:
        """True — ни один шаг не упал целиком. Сбой у одного ученика внутри шага это не меняет."""
        steps = [self._close, self._weeks]
        if self.settings.demo_mode:
            steps.append(self._demo)
        steps += [self._access, self._outbox, self._trainers, self._early, self._issue, self._deliver, self._remind]
        passed = True
        for step in steps:
            try:
                await step()
            except Exception as error:
                record_tick_error()
                log.error("Шаг планировщика %s упал: %s", step.__name__, describe_error(error))
                passed = False
        return passed

    async def _close(self) -> None:
        async with self.session_factory() as s:
            ids = await due_checklist_ids(s, now=self.clock.now())
        for checklist_id in ids:
            try:
                async with self.session_factory() as s:
                    closed = await close_checklist(s, checklist_id, now=self.clock.now())
                    await s.commit()
                if closed is not None and closed.message_id is not None:
                    await self._redraw(checklist_id)
            except Exception as error:
                record_tick_error()
                log.error("Не удалось закрыть чек-лист: %s", describe_error(error))

    # --- недели и очередь сообщений прогрессии -------------------------------------------------------

    async def _weeks(self) -> None:
        async with self.session_factory() as s:
            user_ids = list((await s.scalars(
                select(Checklist.user_id).where(
                    Checklist.week_day == 7, Checklist.closed_at.is_not(None),
                    ~exists().where(ProgramWeek.user_id == Checklist.user_id,
                                    ProgramWeek.program_week == Checklist.program_week),
                ).distinct().order_by(Checklist.user_id)
            )).all())
        for user_id in user_ids:
            try:
                async with self.session_factory() as s:
                    result = await close_due_weeks_detailed(s, user_id, self.clock.now())
                    await s.commit()
                for checklist_id in result.redraw_checklist_ids:
                    await self._redraw(checklist_id)
            except Exception as error:
                record_tick_error()
                log.error("Не удалось закрыть недели: %s", describe_error(error))

    async def _demo(self) -> None:
        """Демо-окружение: «Следующий день» (фаза 2) и ночное окно. Ошибка шага логируется и не валит tick."""
        from natrium.services.demo.next_day import process_demo_step  # поздний импорт: демо нужно только при DEMO_MODE

        await process_demo_step(self.session_factory, self.clock.now())

    async def _redraw(self, checklist_id: int) -> None:
        """Перерисовка сообщения чек-листа после закрытия или перепривязки строк (best effort, после commit)."""
        await show_checklist(self.bot, self.session_factory, checklist_id, self.clock)

    async def _outbox(self) -> None:
        now = self.clock.now()
        async with self.session_factory() as s:
            rows = (await s.execute(
                select(BotOutbox.id, BotOutbox.user_id)
                .where(BotOutbox.kind.not_in(WEB_ONLY_KINDS), BotOutbox.state == "pending", BotOutbox.not_before <= now)
                .order_by(BotOutbox.id)
            )).all()
        paused: set[int] = set()  # пользователи, у которых Telegram попросил подождать: порядок не нарушаем
        for outbox_id, user_id in rows:
            if user_id in paused:
                continue
            try:
                if not await self._send_outbox(outbox_id):
                    paused.add(user_id)
            except Exception as error:
                record_tick_error()
                log.error("Сбой обработки очереди: %s", describe_error(error))

    async def _send_outbox(self, outbox_id: int) -> bool:
        """False — Telegram просил подождать (retry_after), остальные сообщения пользователя пока не шлём."""
        return await send_outbox_message(
            self.bot, self.session_factory, self.clock, outbox_id, settings=self.settings, habits_only=True,
        )

    async def _access(self) -> None:
        await notify_expired(self.session_factory, now=self.clock.now(), settings=self.settings)

    async def _trainers(self) -> None:
        await flush_notifications(self.bot, self.session_factory, self.clock)

    async def _early(self) -> None:
        async with self.session_factory() as s:
            user_ids = list((await s.scalars(
                select(UserProfile.user_id).where(UserProfile.early_checklist_requested_at.is_not(None))
                .order_by(UserProfile.user_id)
            )).all())
        for user_id in user_ids:
            try:
                async with self.session_factory() as s:
                    await early_checklist.process(s, user_id, now=self.clock.now())
                    await s.commit()
            except Exception as error:
                record_tick_error()
                log.error("Сбой досрочной выдачи чек-листа: %s", describe_error(error))

    async def _issue(self) -> None:
        now = self.clock.now()
        async with self.session_factory() as s:
            user_ids = list((await s.scalars(
                select(UserProfile.user_id).where(
                    UserProfile.onboarding_completed_at.is_not(None),
                    UserProfile.checklist_mode.is_not(None),
                    UserProfile.checklist_time.is_not(None),
                    UserProfile.program_start_date.is_not(None),
                )
            )).all())
            statuses = await get_access_statuses(s, user_ids, now=now)
        for user_id in user_ids:
            if not statuses[user_id].is_active:
                continue
            try:
                async with self.session_factory() as s:
                    await issue_checklist(s, user_id, now=self.clock.now())
                    await s.commit()
            except Exception as error:
                record_tick_error()
                log.error("Сбой выдачи чек-листа: %s", describe_error(error))

    # --- доставка ----------------------------------------------------------------------------------

    def _deliverable(self, now: datetime):
        return and_(
            Checklist.closed_at.is_(None),
            Checklist.deadline_at > now,
            or_(
                and_(Checklist.delivery_state == "pending",
                     or_(Checklist.next_attempt_at.is_(None), Checklist.next_attempt_at <= now)),
                and_(Checklist.delivery_state == "uncertain",
                     Checklist.delivery_attempts < MAX_DELIVERY_ATTEMPTS,
                     Checklist.next_attempt_at <= now),
            ),
        )

    async def _deliver(self) -> None:
        now = self.clock.now()
        async with self.session_factory() as s:
            ids = list((await s.scalars(
                select(Checklist.id).where(self._deliverable(now)).order_by(Checklist.scheduled_for, Checklist.id)
            )).all())
        for checklist_id in ids:
            try:
                await self._deliver_one(checklist_id)
            except Exception as error:
                record_tick_error()
                log.error("Сбой доставки чек-листа: %s", describe_error(error))

    async def _deliver_one(self, checklist_id: int) -> None:
        now = self.clock.now()
        async with self.session_factory() as s:
            eligible = (
                await s.execute(select(Checklist.user_id, Checklist.scheduled_for)
                                .where(Checklist.id == checklist_id, self._deliverable(now)))
            ).one_or_none()
            if eligible is None:
                return
            pending = update(Checklist).where(Checklist.id == checklist_id, self._deliverable(now))
            access_start = await continuous_access_start(s, eligible.user_id, now)
            if access_start is None or eligible.scheduled_for < access_start:
                # Чек-лист уже создан. Его можно открыть вручную до сохранённого дедлайна.
                await s.execute(pending.values(delivery_state="failed", last_error="access interrupted"))
                await s.commit()
                return
            row = (await s.execute(
                pending
                .values(delivery_state="sending", delivery_attempts=Checklist.delivery_attempts + 1)
                .returning(Checklist.chat_id)
            )).one_or_none()
            await s.commit()
        if row is None:
            return  # другой tick уже захватил этот чек-лист
        async with self.session_factory() as s:
            built = await build_message(s, checklist_id, now=now)
        assert built is not None
        outcome = await send_text(self.bot, row.chat_id, *built)
        await self._store_delivery(checklist_id, outcome)

    async def _store_delivery(self, checklist_id: int, outcome: Outcome) -> None:
        now = self.clock.now()
        if outcome.kind == "ok":
            values = dict(delivery_state="sent", message_id=outcome.message_id, sent_at=now, last_error=None,
                          next_attempt_at=None)
        elif outcome.kind == "retry_after":
            values = dict(delivery_state="pending", next_attempt_at=now + timedelta(seconds=outcome.retry_after),
                          delivery_attempts=Checklist.delivery_attempts - 1, last_error=outcome.error)
        elif outcome.kind == "failed":
            values = dict(delivery_state="failed", last_error=outcome.error)
        else:
            values = dict(delivery_state="uncertain", next_attempt_at=now + RETRY_PAUSE, last_error=outcome.error)
        async with self.session_factory() as s:
            await s.execute(
                update(Checklist).where(Checklist.id == checklist_id, Checklist.delivery_state == "sending")
                .values(**values)
            )
            closed = await s.scalar(select(Checklist.closed_at).where(Checklist.id == checklist_id))
            await s.commit()
        if outcome.ok and closed is not None and outcome.message_id is not None:
            # Закрыли, пока шла отправка: сообщение должно уйти без кнопок.
            await show_checklist(
                self.bot, self.session_factory, checklist_id, self.clock, message_id=outcome.message_id)

    # --- напоминания -------------------------------------------------------------------------------

    async def _remind(self) -> None:
        now = self.clock.now()
        async with self.session_factory() as s:
            ids = list((await s.scalars(
                select(Checklist.id).where(
                    Checklist.delivery_state == "sent", Checklist.sent_at.is_not(None),
                    Checklist.reminder_state.is_(None), Checklist.completed_at.is_(None),
                    Checklist.closed_at.is_(None),
                ).order_by(Checklist.id)
            )).all())
        for checklist_id in ids:
            try:
                await self._remind_one(checklist_id)
            except Exception as error:
                record_tick_error()
                log.error("Сбой напоминания по чек-листу: %s", describe_error(error))

    async def _remind_one(self, checklist_id: int) -> None:
        now = self.clock.now()
        async with self.session_factory() as s:
            cl = await s.get(Checklist, checklist_id, populate_existing=True)
            if cl is None or cl.reminder_state is not None or cl.sent_at is None:
                return
            action = reminder_action(cl.sent_at, cl.timezone, cl.deadline_at, now)
            if action == "wait":
                return
            if action == "send":
                profile = await s.get(UserProfile, cl.user_id, populate_existing=True)
                access_start = await continuous_access_start(s, cl.user_id, now)
                if (profile is None or not profile.reminders_enabled
                        or access_start is None or min(cl.scheduled_for, cl.sent_at) < access_start):
                    action = "skip"
            if action == "skip":
                await s.execute(update(Checklist).where(Checklist.id == checklist_id, Checklist.reminder_state.is_(None))
                                .values(reminder_state="skipped"))
                await s.commit()
                return
            claimed = (await s.execute(
                update(Checklist)
                .where(Checklist.id == checklist_id, Checklist.reminder_state.is_(None),
                       Checklist.completed_at.is_(None), Checklist.closed_at.is_(None))
                .values(reminder_state="sending").returning(Checklist.chat_id)
            )).one_or_none()
            await s.commit()
            if claimed is None:
                return
            body = await text(s, "checklist.reminder", date=format_report_date(cl.report_date))
        outcome = await send_text(self.bot, claimed.chat_id, body, reminder_keyboard(checklist_id))
        if outcome.kind == "ok":
            values = dict(reminder_state="sent", reminder_sent_at=self.clock.now())
        elif outcome.kind == "retry_after":
            values = dict(reminder_state=None)  # точно не доставлено: следующий tick попробует снова
        elif outcome.kind == "failed":
            values = dict(reminder_state="failed")
        else:
            values = dict(reminder_state="uncertain")  # at-most-once: не повторяем
        async with self.session_factory() as s:
            await s.execute(
                update(Checklist).where(Checklist.id == checklist_id, Checklist.reminder_state == "sending")
                .values(**values)
            )
            await s.commit()
