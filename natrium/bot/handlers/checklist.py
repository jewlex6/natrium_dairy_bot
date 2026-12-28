"""Отметки в чек-листе, повторное открытие (/checklist, «📋 Чек-лист», «Открыть чек-лист» из напоминания).

Перед каждым вызовом Telegram транзакция завершена: соединение с базой не ждёт сети.
"""

import logging
from asyncio import Lock
from datetime import timedelta
from uuid import uuid4
from weakref import WeakValueDictionary

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot import keyboards as kb
from natrium.bot.checklist_message import build_message, show_checklist
from natrium.bot.checklist_view import CB_OPEN, workout_keyboard
from natrium.bot.handlers.navigation import check_access_keyboard, entry_screen, send_page
from natrium.bot.menu_screens import is_tasks_message
from natrium.bot.miniapp import page_keyboard
from natrium.bot.outbox_sender import NIGHT, NOT_SENT_PAUSE, flush_user_outbox
from natrium.bot.screens import (
    NO_SLOT_BEFORE_END, access_status_text, describe_slot, slot_within_access, stage_timing_text,
)
from natrium.bot.telegram_io import Outcome, answer_callback, edit_text, send_text
from natrium.bot.text_limits import utf16_len
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import Assignment, BotOutbox, Checklist, ChecklistLine, Direction, TelegramUser
from natrium.services.access import get_access_status
from natrium.services.checklists import (
    ChecklistSnapshot,
    LineSnapshot,
    MarkResult,
    load_snapshot,
    mark_line,
    mark_reopened,
    next_checklist_plan,
    open_checklists,
)
from natrium.services.day_summary import build_day_summary
from natrium.services.progression import pending_setup_assignments
from natrium.services.progression_outbox import enqueue_message, morning_not_before
from natrium.services.rewards import choose_praise
from natrium.services.texts import format_moment, format_report_date, text
from natrium.services.users import get_profile
from natrium.services.workouts import WORKOUT_LABELS

log = logging.getLogger(__name__)

LINE_CB = r"^cl:\d+:[dnpfe]$"
OPEN_CB = r"^cl:open:\d+$"
WORKOUT_OPEN_CB = r"^cl:\d+:w$"
WORKOUT_STEP_CB = r"^cw:\d+:[0-9a-f]{24}:[soyx]$"
_WORKOUT_DRAFT = "checklist_workout"
_workout_locks: WeakValueDictionary[StorageKey, Lock] = WeakValueDictionary()


async def _send_summary(bot: Bot, session: AsyncSession, checklist_id: int, now) -> None:
    """Итог дня (at-most-once): состояние `sending` уже закоммичено при захвате."""
    body = await build_day_summary(session, checklist_id, now=now)
    cl = await session.get(Checklist, checklist_id, populate_existing=True)
    await session.commit()
    if body is None or cl is None:
        return
    outcome = await send_text(bot, cl.chat_id, body)
    if outcome.kind in ("retry_after", "not_sent"):
        await _queue_summary(session, cl, body, outcome, now)
        return
    # Неизвестный результат не повторяется: итог мог дойти.
    state = {"ok": "sent", "uncertain": "uncertain"}.get(outcome.kind, "failed")
    values: dict = {"summary_state": state}
    if outcome.ok:
        values["summary_sent_at"] = now
    await session.execute(update(Checklist).where(Checklist.id == checklist_id).values(**values))
    await session.commit()


async def _queue_summary(session: AsyncSession, cl: Checklist, body: str, outcome: Outcome, now) -> None:
    """Итог точно не ушёл (лимит частоты или нет связи): то же тело уходит через очередь."""
    pause = timedelta(seconds=outcome.retry_after) if outcome.kind == "retry_after" else NOT_SENT_PAUSE
    profile = await get_profile(session, cl.user_id)
    # Как в очереди: пометка last_error держит порядок сообщений, «night:» не даёт отложить ночной ответ до утра.
    night = profile is not None and morning_not_before(now, profile.timezone) > now
    error = f"{NIGHT}{outcome.error}" if night else outcome.error
    outbox_id = await enqueue_message(
        session, user_id=cl.user_id, kind="day_summary", ref_key=f"day_summary:{cl.id}", body=body,
        not_before=now + pause,
    )
    if outbox_id is not None:
        await session.execute(update(BotOutbox).where(BotOutbox.id == outbox_id).values(last_error=error))
    await session.execute(update(Checklist).where(Checklist.id == cl.id).values(summary_state=None))
    await session.commit()


async def on_mark(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, clock: Clock, settings: Settings, state: FSMContext,
) -> None:
    if await _redirect_old_tasks(callback, session, db_user, clock, settings):
        return
    _, raw_line, action = (callback.data or "").split(":")
    now = clock.now()
    if action in ("d", "e"):
        # Уже выданные кнопки и экран «Мои задания» могут прислать прежний код.
        # Типизированный ответ всё равно проходит через выбор и подтверждение.
        snap, line = await _workout_line(session, db_user.id, int(raw_line), now)
        if snap is not None and line is not None:
            await session.commit()
            await _begin_workout(callback, bot, state, snap, line)
            return
    result = await mark_line(session, user_id=db_user.id, line_id=int(raw_line), action=action, now=now)
    await _finish_mark(callback, bot, session, session_factory, db_user, clock, settings, result, now)


async def _finish_mark(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, clock: Clock, settings: Settings, result: MarkResult, now,
) -> None:
    notice = None
    if result.status == "ok" and result.reaction:
        notice = await choose_praise(session, db_user.id, result.reaction)  # last_praise пишется до commit
    elif notice_key := {"expired": "checklist.cb_expired", "already": "checklist.cb_already",
                        "goal_met": "checklist.cb_goal_met"}.get(result.status):
        notice = await text(session, notice_key)
    await session.commit()  # состояние зафиксировано до любых вызовов Telegram
    # Кнопка перестаёт крутиться сразу, не дожидаясь перерисовки, итога дня и очереди сообщений.
    await answer_callback(callback, notice)
    if result.status == "denied" or result.checklist_id is None:
        return

    if callback.message is not None:
        await show_checklist(
            bot, session_factory, result.checklist_id, clock, message_id=callback.message.message_id)
    for other in result.redraw_checklist_ids:
        await show_checklist(bot, session_factory, other, clock)
    if result.summary_claimed:
        await _send_summary(bot, session, result.checklist_id, now)
    await flush_user_outbox(bot, session_factory, clock, db_user.id, settings=settings, habits_only=True)


async def _workout_line(
    session: AsyncSession, user_id: int, line_id: int, now,
) -> tuple[ChecklistSnapshot | None, LineSnapshot | None]:
    checklist_id = await session.scalar(
        select(Checklist.id).join(ChecklistLine, ChecklistLine.checklist_id == Checklist.id)
        .join(Assignment, Assignment.id == ChecklistLine.assignment_id)
        .where(
            ChecklistLine.id == line_id, Checklist.user_id == user_id, Assignment.direction_code == "activity",
            Assignment.level_snapshot.contains({"key": "activity.three_activities", "composition_version": 1}),
        )
    )
    if checklist_id is None:
        return None, None
    snapshot = await load_snapshot(session, checklist_id, now=now)
    if snapshot is None:
        return None, None
    return snapshot, next((line for line in snapshot.lines if line.line_id == line_id and line.typed_workout), None)


async def _show_workout_choice(
    bot: Bot, message: Message, snap: ChecklistSnapshot, line: LineSnapshot, token: str, workout_type: str | None = None,
) -> None:
    title = ("Какая тренировка была?" if workout_type is None
             else f"Подтвердить отметку «{WORKOUT_LABELS[workout_type]}»?")
    body = f"{format_report_date(snap.report_date)}\n\n{title}\n{line.workout_progress}"
    await edit_text(bot, message.chat.id, message.message_id, body, workout_keyboard(line.line_id, token, workout_type))


async def _redirect_old_tasks(
    callback: CallbackQuery, session: AsyncSession, user: TelegramUser, clock: Clock, settings: Settings,
) -> bool:
    if not isinstance(callback.message, Message) or not is_tasks_message(callback.message):
        return False
    await session.commit()
    await answer_callback(callback)
    await send_page(callback.message, "tasks", session, user, clock, settings)
    return True


async def _begin_workout(
    callback: CallbackQuery, bot: Bot, state: FSMContext, snap: ChecklistSnapshot, line: LineSnapshot,
) -> None:
    message = callback.message
    if not isinstance(message, Message) or snap.closed or line.answer is not None:
        await callback.answer("Эта отметка уже недоступна")
        return
    token = uuid4().hex[:24]
    lock = _workout_locks.setdefault(state.key, Lock())
    async with lock:
        await state.update_data({_WORKOUT_DRAFT: {
            "line": line.line_id, "token": token, "message": message.message_id,
            "type": None, "assignment": line.assignment_id,
        }})
        await _show_workout_choice(bot, message, snap, line, token)
        await callback.answer()


async def on_workout(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, clock: Clock, settings: Settings, state: FSMContext,
) -> None:
    message = callback.message
    if not isinstance(message, Message):
        await callback.answer()
        return
    if await _redirect_old_tasks(callback, session, db_user, clock, settings):
        return
    _, raw_line, *step = (callback.data or "").split(":")
    line_id = int(raw_line)
    now = clock.now()
    if step == ["w"]:
        snap, line = await _workout_line(session, db_user.id, line_id, now)
        await session.commit()
        if snap is None or line is None:
            await callback.answer("Эта отметка уже недоступна")
            return
        await _begin_workout(callback, bot, state, snap, line)
        return

    # Telegram работает в одном процессе. Черновик живёт до замены, отмены
    # или перезапуска. Финальная отметка защищена блокировками БД.
    lock = _workout_locks.setdefault(state.key, Lock())
    async with lock:
        token, action = step
        draft = (await state.get_data()).get(_WORKOUT_DRAFT)
        if (
            not draft or draft["line"] != line_id or draft["token"] != token
            or draft["message"] != message.message_id
        ):
            await session.commit()
            await callback.answer("Этот выбор уже закрыт")
            return
        snap, line = await _workout_line(session, db_user.id, line_id, now)
        if snap is None or line is None:
            await session.commit()
            await state.update_data({_WORKOUT_DRAFT: None})
            await callback.answer("Эта отметка уже недоступна")
            return
        if action == "x" or snap.closed or line.answer is not None or line.assignment_id != draft["assignment"]:
            await session.commit()
            await state.update_data({_WORKOUT_DRAFT: None})
            await show_checklist(bot, session_factory, snap.checklist_id, clock, message_id=message.message_id)
            await callback.answer()
            return
        workout_type = {"s": "strength", "o": "other"}.get(action)
        if workout_type is not None and draft["type"] in (None, workout_type):
            await session.commit()
            await state.update_data({_WORKOUT_DRAFT: {**draft, "type": workout_type}})
            await _show_workout_choice(bot, message, snap, line, token, workout_type)
            await callback.answer()
            return
        if action != "y" or draft["type"] is None:
            await session.commit()
            await callback.answer()
            return
        result = await mark_line(
            session, user_id=db_user.id, line_id=line_id, action="d", now=now, workout_type=draft["type"],
            expected_assignment_id=draft["assignment"],
        )
        await state.update_data({_WORKOUT_DRAFT: None})
        await _finish_mark(
            callback, bot, session, session_factory, db_user, clock, settings, result, now,
        )


async def _resend(bot: Bot, session: AsyncSession, cl: Checklist, now, *, notice: str = "") -> bool:
    built = await build_message(session, cl.id, now=now)
    await session.commit()
    if built is None:
        return False
    body, markup = built
    if notice and utf16_len(body) + utf16_len(notice) + 2 > 4096:
        await send_text(bot, cl.chat_id, notice)
        notice = ""
    outcome = await send_text(bot, cl.chat_id, f"{body}\n\n{notice}" if notice else body, markup)
    if outcome.ok and outcome.message_id is not None:
        await mark_reopened(session, cl.id, message_id=outcome.message_id, now=now)
        await session.commit()
        return True
    return False


async def show_open_checklists(
    bot: Bot, session: AsyncSession, user: TelegramUser, chat_id: int, clock: Clock, settings: Settings,
) -> None:
    now = clock.now()
    status = await get_access_status(session, user.id, now=now)
    profile = await get_profile(session, user.id)
    if profile is None or profile.onboarding_completed_at is None:
        body, markup = await entry_screen("onboarding", session, user.id, profile, status, settings)
        await session.commit()
        await send_text(bot, chat_id, body, markup)
        return
    access = await access_status_text(session, status, settings)
    stage = await stage_timing_text(session, user.id, status)
    notice = f"{access}\n\n{stage}"
    open_list = await open_checklists(session, user.id, now=now)
    if open_list:
        for index, cl in enumerate(open_list):
            deadline = format_moment(cl.deadline_at, profile.timezone)
            reminder = f"Отметки принимаются до {deadline}."
            if index == len(open_list) - 1:
                reminder = f"{reminder}\n\n{notice}"
            await _resend(bot, session, cl, now, notice=reminder)
    else:
        plan = await next_checklist_plan(session, user.id, now=now) if status.is_active else None
        if plan is not None:
            if slot_within_access(plan, status):
                when = describe_slot(plan.slot, profile.timezone, now, relative=False)
                body = await text(session, "checklist.none_open", when=when, report=format_report_date(plan.report_date))
            else:
                body = f"Открытых чек-листов сейчас нет. {NO_SLOT_BEFORE_END}"
            notice = f"{body}\n\n{notice}"
        markup = None if status.is_active else check_access_keyboard(settings, profile)
        await session.commit()
        await send_text(bot, chat_id, notice, markup)
    if not status.is_active:
        return
    # Повторное открытие настройки нового уровня после чек-листа.
    for a in await pending_setup_assignments(session, user.id):
        direction = await session.get(Direction, a.direction_code)
        assert direction is not None
        body = await text(session, "progress.pending_setup", emoji=direction.emoji, title=a.level_snapshot["title"])
        markup = page_keyboard(settings.diary_url, "tasks", label=await text(session, "progress.btn.setup"))
        await session.commit()
        await send_text(bot, chat_id, body, markup)


async def cmd_checklist(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    await show_open_checklists(bot, session, db_user, message.chat.id, clock, settings)


async def on_open(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock) -> None:
    now = clock.now()
    checklist_id = int((callback.data or "").removeprefix(CB_OPEN))
    cl = await session.get(Checklist, checklist_id, populate_existing=True)
    if cl is None or cl.user_id != db_user.id:
        await session.commit()
        await callback.answer()
        return
    if cl.closed_at is not None or now >= cl.deadline_at:
        notice = await text(session, "checklist.cb_expired")
        await session.commit()
        await callback.answer(notice)
        return
    for eligible in await open_checklists(session, db_user.id, now=now):
        if eligible.id == checklist_id:
            await _resend(bot, session, eligible, now)
            break
    await session.commit()
    await callback.answer()


def make_router() -> Router:
    router = Router(name="checklist")
    router.callback_query.register(on_mark, F.data.regexp(LINE_CB))
    router.callback_query.register(on_workout, F.data.regexp(WORKOUT_OPEN_CB) | F.data.regexp(WORKOUT_STEP_CB))
    router.callback_query.register(on_open, F.data.regexp(OPEN_CB))
    router.message.register(cmd_checklist, Command("checklist"))
    router.message.register(cmd_checklist, F.text == kb.BTN_CHECKLIST)
    return router
