"""Меню этапа 04 (фаза B): «🎯 Мои задания», «🗺 Путь», «📊 Статистика», «🏆 Достижения».

Команды: /tasks, /path, /stats, /achievements (и кнопки reply-меню). Каждый экран требует завершённого онбординга
(иначе `checklist.not_set_up`), экран — одно сообщение; навигация внутри экрана правит его inline-кнопками.

Callback-и:
  mt:home | mt:why:<a> | mt:tips:<a> | mt:deep:<a>                    «Мои задания» и карточки задания
  mt:preps | mt:prep_done:<a> | mt:prep:<a>                          Подготовка, отметка, старый вход
  ss:home | ss:basis | ss:basis:path | ss:path | ss:cal:YYYY-MM       Расчёт прогресса и возврат, календарь
Отметки `cl:<line>:e|d` и `mc:<week>` с экрана «Мои задания» работают через существующие обработчики
(handlers/checklist.py, handlers/progress.py), которые перерисовывают экран и сообщение чек-листа.
"""

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot import keyboards as kb
from natrium.bot import menu_screens as screens
from natrium.bot.outbox_sender import flush_user_outbox
from natrium.bot.telegram_io import edit_text, send_text
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import Assignment, TelegramUser, UserProfile
from natrium.services.assignments import complete_prep_later
from natrium.services.texts import text
from natrium.services.users import get_profile

TASKS_CB = r"^mt:(home|preps|(why|tips|deep|prep|prep_done):[0-9]{1,19})$"
STATS_CB = r"^ss:(home|basis|basis:path|path|cal:\d{4}-\d{2})$"


async def _onboarded(session: AsyncSession, user: TelegramUser) -> UserProfile | None:
    profile = await get_profile(session, user.id)
    return profile if profile is not None and profile.onboarding_completed_at is not None else None


async def _send_screen(message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, builder) -> None:
    profile = await _onboarded(session, db_user)
    if profile is None:
        await send_text(bot, message.chat.id, await text(session, "checklist.not_set_up"))
        return
    if profile.awaiting_input and profile.awaiting_input.startswith("settings:"):
        profile.awaiting_input = None  # открытый вопрос настроек закрывается переходом на другой экран
    body, markup = await builder(profile)
    await session.commit()  # состояние зафиксировано до вызова Telegram (get_rewards создаёт строку лениво)
    await send_text(bot, message.chat.id, body, markup)


async def cmd_tasks(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    await _send_screen(message, bot, session, db_user,
                       lambda p: screens.build_tasks(session, db_user.id, clock.now(), settings))


async def cmd_path(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock
) -> None:
    await _send_screen(message, bot, session, db_user, lambda p: screens.build_path(session, db_user.id, clock.now()))


async def cmd_stats(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock
) -> None:
    await _send_screen(message, bot, session, db_user, lambda p: screens.build_stats(session, db_user.id, clock.now()))


async def cmd_achievements(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock
) -> None:
    await _send_screen(message, bot, session, db_user,
                       lambda p: screens.build_achievements(session, db_user.id, clock.now()))


async def _edit(callback: CallbackQuery, bot: Bot, body: str, markup) -> None:
    if callback.message is not None:
        await edit_text(bot, callback.message.chat.id, callback.message.message_id, body, markup)


async def on_tasks(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    if callback.message is None or await _onboarded(session, db_user) is None:
        await callback.answer()
        return
    _, action, *rest = (callback.data or "").split(":")
    now = clock.now()
    toast: str | None = None
    flush = False
    if action == "home":
        body, markup = await screens.build_tasks(session, db_user.id, now, settings)
    elif action in ("preps", "prep"):
        body, markup = await screens.build_preparations(session, db_user.id)
    else:
        assignment_id = int(rest[0])
        if assignment_id >= 2**63:
            await callback.answer(await text(session, "menu.unavailable"))
            return
        if action == "prep_done":
            status = await complete_prep_later(session, db_user.id, assignment_id, now)
            if status == "unavailable":
                await callback.answer(await text(session, "menu.unavailable"))
                return
            body, markup = await screens.build_preparations(session, db_user.id)
            toast = await text(session, "menu.prep_done" if status == "ok" else "checklist.cb_already")
            flush = status == "ok"
        else:
            a = await session.get(Assignment, assignment_id)
            if a is None or a.user_id != db_user.id or a.status != "active":
                await callback.answer(await text(session, "menu.unavailable"))
                return
            body, markup = await screens.build_card_screen(
                session, a, action, settings, nav=lambda c: f"mt:{c}:{assignment_id}", back=kb.CB_TASKS_HOME)
    await session.commit()
    await _edit(callback, bot, body, markup)
    if flush:
        await flush_user_outbox(bot, session_factory, clock, db_user.id)  # статус / достижение
    await callback.answer(toast)


async def on_stats(callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock) -> None:
    if callback.message is None or await _onboarded(session, db_user) is None:
        await callback.answer()
        return
    action = (callback.data or "").removeprefix(kb.CB_STATS)
    now = clock.now()
    if action == "home":
        body, markup = await screens.build_stats(session, db_user.id, now)
    elif callback.data == kb.CB_PATH_HOME:
        body, markup = await screens.build_path(session, db_user.id, now)
    elif callback.data in (kb.CB_STATS_BASIS, kb.CB_PATH_BASIS):
        body, markup = await screens.build_stats_basis(session, db_user.id, from_path=callback.data == kb.CB_PATH_BASIS)
    else:
        year, month = (int(x) for x in action.removeprefix("cal:").split("-"))
        if not 1 <= month <= 12:
            await callback.answer()
            return
        body, markup = await screens.build_calendar(session, db_user.id, year, month, now)
    await session.commit()
    await _edit(callback, bot, body, markup)
    await callback.answer()


def make_router() -> Router:
    router = Router(name="menu")
    for command, button_text, handler in (
        ("tasks", kb.BTN_TASKS, cmd_tasks), ("path", kb.BTN_PATH, cmd_path), ("stats", kb.BTN_STATS, cmd_stats),
        ("achievements", kb.BTN_ACHIEVEMENTS, cmd_achievements),
    ):
        router.message.register(handler, Command(command))
        router.message.register(handler, F.text == button_text)
    router.callback_query.register(on_tasks, F.data.regexp(TASKS_CB))
    router.callback_query.register(on_stats, F.data.regexp(STATS_CB))
    return router
