"""Прогрессия (этап 03): ответы на предложения, карточка нового уровня, проверка привычек, мини-челлендж.

Callback-и (формат — services/progression_messages):
  po:<offer_id>:<option>   ответ на предложение (f:<n> | keep | stay | plan_b | main | tips | return)
  pc:<assignment_id>       старый переход к настройке задания (обрабатывается в navigation)
  hc:<check_id>:y|s|n      проверка закреплённой привычки
  mc:<week>                открыть мини-челленджи недели новым сообщением
  mc:<week>:<direction>    отметить мини-челлендж

Порядок везде один: сервис → commit → только потом Telegram: соединение с базой не ждёт сети. Чужие
и устаревшие кнопки не дают ошибок.
"""

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot import keyboards as kb
from natrium.bot.challenge_view import build_challenges_message
from natrium.bot.checklist_message import show_checklist
from natrium.bot.handlers.navigation import entry_screen
from natrium.bot.miniapp import with_task_links
from natrium.bot.outbox_sender import flush_user_outbox, send_outbox_message
from natrium.bot.telegram_io import answer_callback, edit_text, send_text
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import BotOutbox, Checklist, TelegramUser
from natrium.services.progression import (
    answer_habit_check, answer_offer, complete_challenge, latest_week,
)
from natrium.services.progression_messages import CB_CHALLENGE
from natrium.services.access import get_access_status
from natrium.services.rewards import choose_praise
from natrium.services.texts import text
from natrium.services.users import get_profile

OFFER_CB = r"^po:\d+:[a-z_:0-9]+$"
HABIT_CB = r"^hc:\d+:[ysn]$"
CHALLENGE_OPEN_CB = r"^mc:\d+$"
CHALLENGE_MARK_CB = r"^mc:\d+:[a-z]+$"


async def on_offer(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    _, raw_id, option = (callback.data or "").split(":", 2)
    now = clock.now()
    result = await answer_offer(session, db_user.id, int(raw_id), option, now)
    phrase = None
    if result.status == "ok" and option.startswith("f:"):
        phrase = await choose_praise(session, db_user.id, "raise_frequency")  # повышение частоты: toast-похвала
    notice = None
    if result.status in ("already", "expired"):
        notice = await text(session, f"progress.cb_{result.status}")
    await session.commit()  # состояние зафиксировано до любых вызовов Telegram
    message = callback.message
    if result.status == "ok":
        if message is not None and result.settle_text:
            await edit_text(bot, message.chat.id, message.message_id, result.settle_text,
                            with_task_links(result.reply_markup, settings.diary_url))
        for checklist_id in result.redraw_checklist_ids:
            await show_checklist(bot, session_factory, checklist_id, clock)
        for followup in result.followups:
            await send_text(bot, message.chat.id if message is not None else db_user.telegram_id,
                            followup.body, with_task_links(followup.reply_markup, settings.diary_url))
        await callback.answer(phrase)
    elif result.status == "already":
        await callback.answer(notice)
    elif result.status == "expired":
        if message is not None and getattr(message, "html_text", None):
            await edit_text(bot, message.chat.id, message.message_id, f"{message.html_text}\n\n{notice}")
        await callback.answer(notice)
    else:
        await callback.answer()


async def _send_queued(
    bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession], clock: Clock,
    ref_key: str, settings: Settings,
) -> None:
    """Сообщение очереди, которого пользователь ждёт сразу, уходит тем же механизмом, что у планировщика."""
    outbox_id = await session.scalar(select(BotOutbox.id).where(BotOutbox.ref_key == ref_key))
    await session.commit()
    if outbox_id is not None:
        await send_outbox_message(bot, session_factory, clock, outbox_id, settings=settings, habits_only=True)


async def on_habit(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    _, raw_id, code = (callback.data or "").split(":")
    result = await answer_habit_check(session, db_user.id, int(raw_id), code, clock.now())
    notice = await text(session, "progress.cb_already") if result.status == "already" else None
    await session.commit()
    message = callback.message
    if result.status != "denied" and message is not None and result.text:
        await edit_text(bot, message.chat.id, message.message_id, result.text, result.reply_markup)
    if result.offer_id is not None:
        await _send_queued(bot, session, session_factory, clock, f"offer:{result.offer_id}", settings)
    await callback.answer(notice)


async def cmd_challenges(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    profile = await get_profile(session, db_user.id)
    status = await get_access_status(session, db_user.id, now=clock.now())
    if not status.is_active or profile is None or profile.onboarding_completed_at is None:
        body, markup = await entry_screen("home", session, db_user.id, profile, status, settings)
    elif week := await latest_week(session, db_user.id):
        body, markup = await build_challenges_message(session, db_user.id, week)
    else:
        body, markup = await text(session, "challenges.not_started"), None
    await session.commit()
    await send_text(bot, message.chat.id, body, markup)


async def _markable(session: AsyncSession, user_id: int, week: int) -> bool:
    current = await latest_week(session, user_id)
    return week >= 1 and week in (current, current - 1)


async def on_challenges_open(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser) -> None:
    week = int((callback.data or "").removeprefix(CB_CHALLENGE))
    if callback.message is None or not await _markable(session, db_user.id, week):
        notice = await text(session, "progress.cb_challenge_unavailable")
        await session.commit()
        await callback.answer(notice)
        return
    body, markup = await build_challenges_message(session, db_user.id, week)
    await session.commit()
    await send_text(bot, callback.message.chat.id, body, markup)
    await callback.answer()


async def on_challenge(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    raw_week, direction = (callback.data or "").removeprefix(CB_CHALLENGE).split(":")
    week = int(raw_week)
    result = await complete_challenge(session, db_user.id, week, direction, clock.now())
    await session.commit()
    message = callback.message
    # Перерисовываем и после отказа: челлендж могли убрать, пока сообщение висело в чате.
    view = None
    if message is not None and await _markable(session, db_user.id, week):
        view = await build_challenges_message(session, db_user.id, week)
    checklist_ids = (await session.scalars(select(Checklist.id).where(
        Checklist.user_id == db_user.id, Checklist.program_week == week, Checklist.closed_at.is_(None),
        Checklist.message_id.is_not(None),
    ))).all() if result.status == "ok" else ()
    key = {"ok": "progress.cb_challenge_done", "already": "progress.cb_challenge_already"}.get(
        result.status, "progress.cb_challenge_unavailable")
    notice = await text(session, key)
    await session.commit()
    await answer_callback(callback, notice)
    if view is not None:
        await edit_text(bot, message.chat.id, message.message_id, *view)
    for checklist_id in checklist_ids:
        await show_checklist(bot, session_factory, checklist_id, clock)
    if result.status == "ok":
        await flush_user_outbox(bot, session_factory, clock, db_user.id, settings=settings, habits_only=True)


def make_router() -> Router:
    router = Router(name="progress")
    router.callback_query.register(on_offer, F.data.regexp(OFFER_CB))
    router.callback_query.register(on_habit, F.data.regexp(HABIT_CB))
    router.callback_query.register(on_challenges_open, F.data.regexp(CHALLENGE_OPEN_CB))
    router.callback_query.register(on_challenge, F.data.regexp(CHALLENGE_MARK_CB))
    router.message.register(cmd_challenges, F.text == kb.BTN_CHALLENGES)
    return router
