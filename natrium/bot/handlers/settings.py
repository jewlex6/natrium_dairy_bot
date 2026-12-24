"""Настройки (спецификация, раздел 8): режим, время, часовой пояс, напоминания. Доступны после онбординга.

Callback-и:
  st:mode | st:mode:morning | st:mode:evening
  st:time
  st:tz | st:tz:pick:<idx> | st:tz:other
  st:rem                      переключить напоминания
  st:goals                    «Мои цели» (просмотр); st:goal:long | st:goal:short — изменить цель; st:home — назад
Текстовый ввод (awaiting_input): settings:time (только время), settings:time:<mode> (смена режима вместе
с временем, если старое время не подходит новому режиму), settings:timezone, settings:goal_long | settings:goal_short.
Вопрос настроек — одно сообщение: после принятого ответа оно правится в результат, ввод пользователя
удаляется; ошибка ввода правит вопрос (см. Ctx в handlers/onboarding.py).
"""

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from natrium.bot import keyboards as kb
from natrium.bot.handlers.onboarding import GOAL_MAX_LEN, Ctx, ask_timezone, make_ctx, tz_summary, validate_time
from natrium.bot.menu_screens import build_goals
from natrium.bot.miniapp import page_keyboard
from natrium.bot.screens import access_status_text, next_checklist_text, stage_timing_text
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.services.access import get_access_status
from natrium.services.schedule import MORNING, format_time, time_allowed, time_range_text, valid_timezone
from natrium.services.texts import text
from natrium.services.timezone_detect import SETTINGS_PICKER
from natrium.services.timezones import TIMEZONES, tz_label
from sqlalchemy.ext.asyncio import AsyncSession

MODE_BY_CODE = {"morning": "morning_yesterday", "evening": "evening_today"}


async def show_settings(ctx: Ctx, message_id: int | None = None) -> None:
    """Экран настроек: новым сообщением или правкой (message_id) выбранного вопроса."""
    p = ctx.profile
    mode_key = "settings.mode_evening" if p.checklist_mode == "evening_today" else "settings.mode_morning"
    body = await text(
        ctx.session, "settings.title",
        mode=await text(ctx.session, mode_key),
        time=format_time(p.checklist_time) if p.checklist_time else "—",
        tz=tz_label(p.timezone, ctx.now),
        reminders=await text(ctx.session, "settings.on" if p.reminders_enabled else "settings.off"),
    )
    status = await get_access_status(ctx.session, ctx.user.id, now=ctx.now)
    access = await access_status_text(ctx.session, ctx.user.id, status, p.timezone, ctx.settings)
    stage = await stage_timing_text(ctx.session, ctx.user.id, status)
    body = f"{body}\n\n{access}\n\n{stage}"
    markup = kb.settings_keyboard(p.reminders_enabled)
    if message_id is None:
        await ctx.send(body, markup)
    else:
        await ctx.settle(message_id, body, markup)


async def _show_goals(ctx: Ctx, message_id: int | None) -> None:
    """Экран «Мои цели»: правкой сообщения (или новым, если правка не удалась)."""
    ctx.profile.awaiting_input = None
    body, markup = await build_goals(ctx.session, ctx.profile)
    await ctx.settle(message_id, body, markup)


async def _after_change(ctx: Ctx, message_id: int | None, *, summary: str | None = None) -> None:
    """Результат: «Следующий чек-лист придёт … — за …» (или статус доступа) правкой вопроса; ввод удаляется."""
    ctx.profile.awaiting_input = None
    status = await get_access_status(ctx.session, ctx.user.id, now=ctx.now)
    body = await next_checklist_text(
        ctx.session, ctx.user, ctx.profile, now=ctx.now, settings=ctx.settings, status=status,
    )
    result = body or await text(ctx.session, "settings.saved")
    if status.is_active:
        access = await access_status_text(ctx.session, ctx.user.id, status, ctx.profile.timezone, ctx.settings)
        result = f"{result}\n\n{access}"
    stage = await stage_timing_text(ctx.session, ctx.user.id, status)
    result = f"{result}\n\n{stage}"
    await ctx.settle(
        message_id, f"{summary}\n\n{result}" if summary else result, page_keyboard(ctx.settings.diary_url, "settings"),
    )
    await ctx.drop_user_message()


async def confirm_detected_timezone(ctx: Ctx, message_id: int) -> None:
    await _after_change(ctx, message_id, summary=await tz_summary(ctx))


async def _ready(ctx: Ctx) -> bool:
    if ctx.profile.onboarding_completed_at is None:
        await ctx.say("checklist.not_set_up")
        return False
    return True


async def cmd_settings(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    ctx = await make_ctx(bot, session, db_user, message.chat.id, clock, settings, lock=True)
    if await _ready(ctx):
        ctx.profile.awaiting_input = None
        ctx.profile.timezone_request = None
        await show_settings(ctx)


async def on_settings(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    if callback.message is None:
        await callback.answer()
        return
    ctx = await make_ctx(bot, session, db_user, callback.message.chat.id, clock, settings, lock=True)
    if not await _ready(ctx):
        await callback.answer()
        return
    p = ctx.profile
    mid = callback.message.message_id
    action = (callback.data or "").removeprefix("st:")
    if action == "tz:other" or action.startswith(("tz:other:", "tz:pick:")):
        parts = action.split(":")
        plain_length = 2 if parts[1] == "other" else 3
        if len(parts) > plain_length:
            action = ":".join(parts[:-1])
            if p.awaiting_input != SETTINGS_PICKER or p.prompt_message_id != mid or p.timezone_request != parts[-1]:
                await callback.answer()
                return
        elif p.timezone_request is not None:
            await callback.answer()
            return
    p.awaiting_input = None
    p.timezone_request = None
    if action == "mode":
        await ctx.ask_key("settings.mode_pick", kb.mode_keyboard("st:mode:"))
    elif action.startswith("mode:") and action[5:] in MODE_BY_CODE:
        new_mode = MODE_BY_CODE[action[5:]]
        if new_mode == p.checklist_mode:
            await show_settings(ctx, mid)
        elif p.checklist_time and time_allowed(new_mode, p.checklist_time):
            p.checklist_mode = new_mode
            await _after_change(ctx, mid)
        else:  # время не подходит новому режиму: режим применится вместе с новым временем
            p.awaiting_input = f"settings:time:{new_mode}"
            await ctx.show_in(mid, await text(ctx.session, "settings.time_ask_mode", range=time_range_text(new_mode)))
    elif action == "time":
        p.awaiting_input = "settings:time"
        await ctx.ask_key("settings.time_ask", range=time_range_text(p.checklist_mode or MORNING))
    elif action == "tz":
        await ask_timezone(ctx, settings_picker=True)
    elif action == "tz:other":
        p.awaiting_input = "settings:timezone"
        await ctx.show_in(mid, await text(ctx.session, "onboarding.tz_other"))
    elif action.startswith("tz:pick:") and action[8:].isdigit() and int(action[8:]) < len(TIMEZONES):
        p.timezone = TIMEZONES[int(action[8:])][1]
        await _after_change(ctx, mid)
    elif action == "home":
        await show_settings(ctx, mid)
    elif action == "goals":
        await _show_goals(ctx, mid)
    elif action in ("goal:long", "goal:short"):
        p.awaiting_input = "settings:goal_" + action.removeprefix("goal:")
        await ctx.show_in(mid, await text(ctx.session, f"goals.ask_{action.removeprefix('goal:')}"), _goal_cancel(ctx))
    elif action == "rem":
        p.reminders_enabled = not p.reminders_enabled
        key = "settings.reminders_on" if p.reminders_enabled else "settings.reminders_off"
        await ctx.settle(mid, await text(ctx.session, key), kb.settings_keyboard(p.reminders_enabled))
    await callback.answer()


def _goal_cancel(ctx: Ctx):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Отмена", callback_data=kb.CB_GOALS)]])


async def handle_text(ctx: Ctx, raw: str, awaiting: str) -> None:
    """Текстовый ввод настроек (вызывается из handlers/text_input.py)."""
    p = ctx.profile
    if p.onboarding_completed_at is None:
        return
    pid = p.prompt_message_id
    if awaiting in ("settings:goal_long", "settings:goal_short"):
        value = raw.strip()
        if not value:
            return
        kind = awaiting.removeprefix("settings:goal_")
        if len(value) > GOAL_MAX_LEN:
            await ctx.reject(await text(ctx.session, f"goals.ask_{kind}"), await text(ctx.session, "onboarding.goal_too_long"),
                             _goal_cancel(ctx))
            return
        setattr(p, f"goal_{kind}", value)  # хранится как есть, экранируется при показе
        await _show_goals(ctx, pid)
        await ctx.drop_user_message()
    elif awaiting == "settings:timezone":
        name = raw.strip()
        if not valid_timezone(name):
            await ctx.reject(
                await text(ctx.session, "onboarding.tz_other"), await text(ctx.session, "onboarding.bad_timezone"),
                kb.timezone_keyboard(kb.CB_TZ_SETTINGS),
            )
            return
        p.timezone = name
        await _after_change(ctx, pid)
    elif awaiting.startswith("settings:time"):
        with_mode = awaiting.startswith("settings:time:")
        mode = (awaiting.removeprefix("settings:time:") if with_mode else p.checklist_mode) or MORNING
        parsed, error = await validate_time(ctx, raw, mode)
        if parsed is None:
            key = "settings.time_ask_mode" if with_mode else "settings.time_ask"
            await ctx.reject(await text(ctx.session, key, range=time_range_text(mode)), error or "")
            return
        p.checklist_mode, p.checklist_time = mode, parsed
        await _after_change(ctx, pid)


def make_router() -> Router:
    router = Router(name="settings")
    router.message.register(cmd_settings, Command("settings"))
    router.message.register(cmd_settings, F.text == kb.BTN_SETTINGS)
    router.callback_query.register(on_settings, F.data.startswith("st:"))
    return router
