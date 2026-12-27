"""«Следующий день»: двухфазное продвижение демо-ученика без изменения глобальных часов + ночное окно.

Фаза 1 (`request_next_day`, действие панели/CLI): у ученика есть открытый чек-лист (не закрыт, дедлайн впереди) —
ему ставится `deadline_at = now`; в `demo_states` ставится маркер запроса. Закрывает день обычный реальный тик
планировщика по обычным правилам (missed, событие, серия, правка сообщения без кнопок, закрытие недели, итог недели).

Фаза 2 (`process_demo_step`, шаг планировщика `_demo`, только при DEMO_MODE; после `_weeks`, до `_outbox`):
для учеников с маркером, когда открытых чек-листов и недель «на закрытие» нет, считается `next_checklist_plan`
по реальному now; если пришлось бы ждать, чек-лист выдаётся в виртуальный момент слота следующей отчётной даты
(`issue_checklist(now=max(now, slot))`) и маркер снимается. Выданный чек-лист имеет дедлайн в будущем и доставляется
обычным `_deliver` в том же тике. Демо-ученик так может «уйти вперёд» реального календаря — это допустимо:
остальных учеников и глобальные часы это не затрагивает. Если выдать нельзя (нет доступа в момент слота,
онбординг не завершён), маркер снимается, причина пишется в `demo_states.last_note` (её показывает панель).

Ночное окно (там же): у учеников с is_demo сообщения bot_outbox в `pending` с `not_before > now` получают
`not_before = now`, чтобы итоги, карточки и награды не ждали 08:00 (так же уведомления их тренерам). Других учеников шаг не трогает.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.config import Settings
from natrium.models import BotOutbox, Checklist, DemoState, TelegramUser, TrainerNotification, UserProfile
from natrium.services.nutrition.report_delivery import REPORT_KIND
from natrium.services.checklists import issue_checklist, next_checklist_plan, weeks_pending
from natrium.services.demo.constants import NEXT_DAY_STALE_AFTER_MINUTES
from natrium.services.demo.guard import DemoError, ensure_demo
from natrium.services.demo.state import get_state, set_state

from natrium.runtime_health import record_tick_error
from natrium.runtime_logging import describe_error

log = logging.getLogger(__name__)

ALREADY_REQUESTED = "Следующий день уже запрошен, придёт при ближайшем тике."


async def request_next_day(session: AsyncSession, user: TelegramUser, now: datetime, settings: Settings) -> str:
    """Фаза 1. Не коммитит. Возвращает текст уведомления."""
    ensure_demo(settings, user)
    profile = await session.get(UserProfile, user.id, populate_existing=True)
    if profile is None or profile.onboarding_completed_at is None:
        raise DemoError("Онбординг не завершён: «Следующий день» доступен после настройки (подготовьте сценарий).")
    state = await get_state(session, user.id)
    if state is not None and state.next_day_requested_at is not None:
        return ALREADY_REQUESTED
    closing = list((await session.scalars(
        select(Checklist.id).where(Checklist.user_id == user.id, Checklist.closed_at.is_(None),
                                   Checklist.deadline_at > now).with_for_update()
    )).all())
    if closing:
        await session.execute(update(Checklist).where(Checklist.id.in_(closing)).values(deadline_at=now))
    note = ("Следующий день запрошен: открытый день закроется, новый чек-лист придёт при ближайшем тике (до 30 с)."
            if closing else
            "Следующий день запрошен: новый чек-лист придёт при ближайшем тике (до 30 с).")
    await set_state(session, user.id, now, next_day_requested_at=now, last_note=note)
    return note


@dataclass
class DemoStepReport:
    issued: list[int] = field(default_factory=list)  # ученики, которым выдан чек-лист
    dropped: list[int] = field(default_factory=list)  # ученики, у которых маркер снят без выдачи
    waiting: list[int] = field(default_factory=list)
    released: int = 0  # сообщений ночного окна


async def _process_marker(session: AsyncSession, state: DemoState, now: datetime) -> str:
    """Фаза 2 для одного ученика. Возвращает 'issued' | 'dropped' | 'waiting'."""
    user_id, requested = state.user_id, state.next_day_requested_at
    assert requested is not None
    if now - requested > timedelta(minutes=NEXT_DAY_STALE_AFTER_MINUTES):
        await set_state(session, user_id, now, next_day_requested_at=None,
                        last_note="Следующий день не выполнен: запрос устарел (планировщик не отвечал).")
        return "dropped"
    open_cl = (await session.execute(
        select(Checklist.id, Checklist.created_at).where(Checklist.user_id == user_id, Checklist.closed_at.is_(None))
    )).all()
    if open_cl:
        if all(created >= requested for _, created in open_cl):  # новый день уже выдан обычным порядком
            await set_state(session, user_id, now, next_day_requested_at=None,
                            last_note="Новый день уже выдан по обычному расписанию.")
            return "dropped"
        return "waiting"  # открытый день ещё не закрыт тиком
    if await weeks_pending(session, user_id):
        return "waiting"
    plan = await next_checklist_plan(session, user_id, now=now)
    if plan is None:
        await set_state(session, user_id, now, next_day_requested_at=None,
                        last_note="Следующий день не выдан: онбординг не завершён.")
        return "dropped"
    if plan.action == "issue":  # по реальному времени чек-лист уже можно выдать: его выдаст обычный `_issue`
        await set_state(session, user_id, now, next_day_requested_at=None,
                        last_note=f"Чек-лист за {plan.report_date:%d.%m} выдаётся по обычному расписанию.")
        return "dropped"
    virtual = max(now, plan.slot)
    cl = await issue_checklist(session, user_id, now=virtual)
    if cl is None:
        await set_state(session, user_id, now, next_day_requested_at=None,
                        last_note=f"Следующий день не выдан: нет доступа в момент слота за {plan.report_date:%d.%m}. "
                                  "Откройте доступ и повторите.")
        return "dropped"
    await set_state(session, user_id, now, next_day_requested_at=None,
                    last_note=f"Выдан чек-лист за {cl.report_date:%d.%m} (день {cl.program_day_index}, "
                              f"неделя {cl.program_week}).")
    return "issued"


async def process_demo_step(session_factory: async_sessionmaker[AsyncSession], now: datetime) -> DemoStepReport:
    """Шаг планировщика `_demo`: фаза 2 «Следующего дня» и ночное окно. Каждый ученик — в своей транзакции."""
    report = DemoStepReport()
    async with session_factory() as s:
        user_ids = list((await s.scalars(
            select(DemoState.user_id).where(DemoState.next_day_requested_at.is_not(None)).order_by(DemoState.user_id)
        )).all())
    for user_id in user_ids:
        try:
            async with session_factory() as s:
                state = await get_state(s, user_id)
                if state is None or state.next_day_requested_at is None:
                    continue
                demo = await s.scalar(select(TelegramUser.is_demo).where(TelegramUser.id == user_id))
                if not demo:  # метку сняли: маркер просто убираем
                    await set_state(s, user_id, now, next_day_requested_at=None)
                    await s.commit()
                    continue
                outcome = await _process_marker(s, state, now)
                await s.commit()
            {"issued": report.issued, "dropped": report.dropped, "waiting": report.waiting}[outcome].append(user_id)
        except Exception as error:
            record_tick_error()
            log.error("Сбой демо-сценария «Следующий день»: %s", describe_error(error))
    report.released = await release_demo_outbox(session_factory, now)
    return report


async def release_demo_outbox(session_factory: async_sessionmaker[AsyncSession], now: datetime) -> int:
    """Ночное окно у демо-учеников: отложенные до 08:00 сообщения bot_outbox становятся готовыми сейчас.

    Планировщик зовёт это и в шаге `_demo` (до `_outbox`), и после `_content`: карточки контента, поставленные в
    этом же тике, уходят сразу вместе с чек-листом, а не тиком позже. Возвращает число отпущенных сообщений.
    """
    try:
        async with session_factory() as s:
            result = await s.execute(
                update(BotOutbox).where(
                    BotOutbox.kind != REPORT_KIND, BotOutbox.state == "pending", BotOutbox.not_before > now,
                    # пауза перед повтором после сбоя — не ночное ожидание
                    or_(BotOutbox.last_error.is_(None), BotOutbox.last_error.like("held:%")),
                    BotOutbox.user_id.in_(select(TelegramUser.id).where(TelegramUser.is_demo.is_(True))),
                ).values(not_before=now)
            )
            notices = await s.execute(
                update(TrainerNotification).where(
                    TrainerNotification.state == "pending", TrainerNotification.not_before > now,
                    TrainerNotification.user_id.in_(select(TelegramUser.id).where(TelegramUser.is_demo.is_(True))),
                ).values(not_before=now)
            )
            await s.commit()
            return (result.rowcount or 0) + (notices.rowcount or 0)
    except Exception as error:
        record_tick_error()
        log.error("Демо: ночное окно: %s", describe_error(error))
        return 0
