"""Онбординг (спецификация, раздел 7): пояс → режим → время → цели → три карточки → финал.

Состояние хранится в БД, aiogram FSM не используется:
  * user_profiles.onboarding_step — timezone | mode | time | goal_long | goal_short | tasks | done;
  * user_profiles.awaiting_input — какого текстового ввода ждём (timezone, checklist_time, goal_long, goal_short,
    param:<assignment_id>:<key>); текст ловит handlers/text_input.py;
  * assignments.setup_step — шаг карточки задания (логика — services/assignments, здесь только Telegram).
Повторное «Настроить» продолжает с текущего шага, включая карточку на её setup_step. Повторный вход в начатую
настройку («Начать», «Продолжить настройку», старая «Настроить») не показывает вводный текст: открытый вопрос
переносится вниз чата (resume_onboarding), чтобы в чате оставалась одна живая копия.

Callback-и:
  onboarding:start                       «Настроить»
  ob:tz:keep | ob:tz:change | ob:tz:pick:<idx> | ob:tz:other
  ob:mode:morning | ob:mode:evening
  ob:skip                                пропустить цель
  as:<assignment_id>:v:<key>             вариант продвинутого задания
  as:<assignment_id>:f:<n>               частота / цель
  as:<assignment_id>:ad                  «Уже делаю это»
  as:<assignment_id>:d:<weekday>         переключить день (0 = пн)
  as:<assignment_id>:ok                  «Готово» на шаге дней
  as:<assignment_id>:pd | :pl            подготовительный шаг: сделано / пропустить (pl — старый код кнопки)

Принцип чата: каждый вопрос — одно сообщение бота. После принятого ответа оно правится в короткий итог
без клавиатуры, сообщение пользователя удаляется, новое сообщение — только для следующего вопроса.
id открытого вопроса хранится в user_profiles.prompt_message_id; если правка не удалась — итог/ошибка
уходят новым сообщением (онбординг не зависит от исхода Telegram).
"""

import html
import secrets
from dataclasses import dataclass
from datetime import datetime, time
from urllib.parse import urlencode, urlsplit

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from natrium.bot import keyboards as kb
from natrium.bot.checklist_message import redraw_checklist
from natrium.bot.outbox_sender import flush_user_outbox
from natrium.bot.miniapp import page_keyboard
from natrium.bot.screens import (
    NO_SLOT_BEFORE_END, access_status_text, describe_slot, next_checklist_text, slot_within_access, user_timezone,
)
from natrium.bot.telegram_io import delete_message, edit_markup, edit_text, send_text
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import Assignment, Direction, TelegramUser, UserProfile
from natrium.services import assignments as asg
from natrium.services.rewards import get_rewards
from natrium.services.access import AccessStatus, format_access_end, get_access_status
from natrium.services.checklists import next_checklist_plan
from natrium.services.events import record_event
from natrium.services.level_variants import ALTERNATIVE_VARIANT, MAIN_VARIANT, VARIANT_OPTIONS
from natrium.services.schedule import (
    EVENING,
    MORNING,
    first_report_date,
    format_time,
    parse_time,
    time_allowed,
    time_range_text,
    valid_timezone,
)
from natrium.services.texts import format_report_date, load_texts, render, text
from natrium.services.timezone_detect import SETTINGS_PICKER
from natrium.services.timezones import TIMEZONES, tz_label
from natrium.services.users import get_profile

GOAL_MAX_LEN = 500
DAY_LABELS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
MODE_BY_CODE = {"morning": MORNING, "evening": EVENING}


@dataclass
class Ctx:
    """Всё, что нужно шагу онбординга или настроек, чтобы что-то показать."""

    bot: Bot
    session: AsyncSession
    user: TelegramUser
    profile: UserProfile
    chat_id: int
    now: datetime
    settings: Settings
    user_message_id: int | None = None  # сообщение пользователя с вводом (удаляем после обработки)
    lead: str | None = None  # строка над следующим вопросом (ask); используется один раз

    async def send(self, body: str, markup=None, *, reply_markup=None):
        await self.session.commit()  # состояние зафиксировано до вызова Telegram
        return await send_text(self.bot, self.chat_id, body, markup or reply_markup)

    async def say(self, key: str, markup=None, *, raw=None, **values):
        return await self.send(await text(self.session, key, raw=raw, **values), markup)

    async def _remember_prompt(self, message_id: int | None) -> None:
        """Короткий отдельный commit: id вопроса известен только после отправки."""
        self.profile.prompt_message_id = message_id
        await self.session.commit()

    async def ask(self, body: str, markup=None):
        """Новый вопрос отдельным сообщением; его id запоминается как открытый вопрос."""
        if self.lead:
            body, self.lead = f"{self.lead}\n\n{body}", None
        out = await self.send(body, markup)
        await self._remember_prompt(out.message_id if out.ok else None)
        return out

    async def ask_key(self, key: str, markup=None, **values):
        return await self.ask(await text(self.session, key, **values), markup)

    async def show_in(self, message_id: int | None, body: str, markup=None):
        """Вопрос/подшаг в уже существующем сообщении (правка); без сообщения или при сбое правки — новое."""
        self.profile.prompt_message_id = message_id
        await self.session.commit()
        if message_id is not None:
            out = await edit_text(self.bot, self.chat_id, message_id, body, markup)
            if out.ok:
                return out
        return await self.ask(body, markup)

    async def settle(self, message_id: int | None, body: str, markup=None):
        """Вопрос получил принятый ответ: сообщение правится в итог. При сбое правки итог идёт новым сообщением."""
        self.profile.prompt_message_id = None
        await self.session.commit()
        if message_id is not None:
            out = await edit_text(self.bot, self.chat_id, message_id, body, markup)
            if out.ok:
                return out
        return await send_text(self.bot, self.chat_id, body, markup)

    async def drop_user_message(self) -> None:
        if self.user_message_id is not None:
            mid, self.user_message_id = self.user_message_id, None
            await delete_message(self.bot, self.chat_id, mid)

    async def reject(self, question: str, error: str, markup=None) -> None:
        """Неверный ввод: сообщение пользователя удаляется, вопрос правится (вопрос + строка ошибки)."""
        await self.drop_user_message()
        body = f"{question}\n\n⚠️ {error}"
        await self.session.commit()
        pid = self.profile.prompt_message_id
        if pid is not None:
            if (await edit_text(self.bot, self.chat_id, pid, body, markup)).ok:
                return
        await self.ask(body, markup)


async def make_ctx(
    bot: Bot, session: AsyncSession, user: TelegramUser, chat_id: int, clock: Clock, settings: Settings,
    *, lock: bool = False,
) -> Ctx:
    profile = await get_profile(session, user.id, lock=lock)
    assert profile is not None
    return Ctx(bot, session, user, profile, chat_id, clock.now(), settings)


# --- вход ------------------------------------------------------------------------------------------

async def show_onboarding_entry(
    message: Message, session: AsyncSession, user: TelegramUser, status: AccessStatus, settings: Settings
) -> None:
    """Вызывается из «Начать» только при активном доступе."""
    tz = await user_timezone(session, user, settings)
    assert status.ends_at is not None
    body = await text(session, "onboarding.entry", ends_on=format_access_end(status.ends_at, tz))
    await message.answer(body, reply_markup=kb.onboarding_entry_keyboard())


async def show_already_configured(ctx: Ctx) -> None:
    body = await text(ctx.session, "onboarding.already_configured")
    nxt = await next_checklist_text(ctx.session, ctx.user, ctx.profile, now=ctx.now, settings=ctx.settings)
    await ctx.send(f"{body}\n\n{nxt}".strip(), reply_markup=kb.main_menu())


async def on_onboarding_start(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    if callback.message is None:
        await callback.answer()
        return
    ctx = await make_ctx(bot, session, db_user, callback.message.chat.id, clock, settings, lock=True)
    if ctx.profile.onboarding_completed_at is not None:
        await show_already_configured(ctx)
    elif ctx.profile.onboarding_step is None:
        status = await get_access_status(session, db_user.id, now=ctx.now)
        if not status.is_active:  # начать можно только с активным доступом, продолжить — и без него
            tz = await user_timezone(session, db_user, settings)
            await ctx.send(await access_status_text(session, db_user.id, status, tz, settings), kb.no_access_keyboard())
        else:
            ctx.profile.onboarding_step = "timezone"
            await show_step(ctx)
    else:
        await resume_onboarding(ctx)
    await callback.answer()


def onboarding_in_progress(profile: UserProfile | None) -> bool:
    return profile is not None and profile.onboarding_completed_at is None and profile.onboarding_step is not None


async def resume_onboarding(ctx: Ctx) -> None:
    """Повторный вход в начатую настройку: без вводного текста, текущий вопрос — новым сообщением внизу чата.

    Прежняя копия открытого вопроса удаляется; если удалить нельзя (например, сообщение старше 48 ч), с неё
    снимаются кнопки. Ответы и выбор на карточке сохраняются: шаг показывается в своём состоянии.
    """
    old = ctx.profile.prompt_message_id
    ctx.profile.timezone_request = None
    if old is not None:
        await ctx.session.commit()
        if not (await delete_message(ctx.bot, ctx.chat_id, old)).ok:
            await edit_markup(ctx.bot, ctx.chat_id, old)
    await get_profile(ctx.session, ctx.user.id, lock=True)
    ctx.lead = await text(ctx.session, "onboarding.resumed")
    await show_step(ctx)


# --- шаги ------------------------------------------------------------------------------------------

async def show_step(ctx: Ctx, *, intro: bool = False) -> None:
    """Показывает вопрос текущего шага и выставляет awaiting_input."""
    p, step = ctx.profile, ctx.profile.onboarding_step
    p.awaiting_input = None
    if step == "timezone":
        await ask_timezone(ctx)
    elif step == "mode":
        await ctx.ask_key("onboarding.mode", kb.mode_keyboard("ob:mode:"))
    elif step == "time":
        p.awaiting_input = "checklist_time"
        await ctx.ask_key("onboarding.time", range=time_range_text(p.checklist_mode or MORNING))
    elif step in ("goal_long", "goal_short"):
        p.awaiting_input = step
        await ctx.ask_key(f"onboarding.{step}", kb.skip_keyboard())
    elif step == "tasks":
        await continue_tasks(ctx, intro=intro)
    elif step == "done":
        await show_already_configured(ctx)


async def finish_step(ctx: Ctx, next_step: str, message_id: int | None, summary: str) -> None:
    """Принятый ответ: состояние → итог в сообщении вопроса → удаление ввода → следующий вопрос."""
    ctx.profile.timezone_request = None
    ctx.profile.onboarding_step = next_step
    ctx.profile.awaiting_input = None
    if next_step == "mode":
        # Сюда может прийти ранее открытая Web App для определения часового пояса.
        await ctx.settle(message_id, summary, page_keyboard(ctx.settings.diary_url, "onboarding"))
        return
    await ctx.settle(message_id, summary)
    await ctx.drop_user_message()
    await show_step(ctx, intro=next_step == "tasks")


def _guard(profile: UserProfile, expected: str) -> bool:
    return profile.onboarding_completed_at is None and profile.onboarding_step == expected


async def _resume(ctx: Ctx) -> None:
    """Кнопка от устаревшего шага: показываем актуальный."""
    if ctx.profile.onboarding_completed_at is not None:
        await show_already_configured(ctx)
    elif ctx.profile.onboarding_step:
        if ctx.profile.onboarding_step == "timezone":
            await get_profile(ctx.session, ctx.user.id, lock=True)
        await show_step(ctx)


async def ask_timezone(ctx: Ctx, *, settings_picker: bool = False) -> None:
    """Привязывает одноразовую ссылку к новому вопросу в личном чате."""
    profile = ctx.profile
    url = urlsplit(ctx.settings.diary_url)
    request = None
    if url.scheme == "https" and url.netloc and ctx.chat_id == ctx.user.telegram_id:
        request = secrets.token_urlsafe(24)
    auto_url = url._replace(path="/", query=urlencode({"screen": "timezone", "request": request}),
                            fragment="").geturl() if request else None
    if settings_picker:
        profile.awaiting_input = SETTINGS_PICKER if request else None
        body = await text(ctx.session, "onboarding.tz_pick")
        markup = kb.timezone_keyboard(kb.CB_TZ_SETTINGS, auto_url, request)
    else:
        body = await text(ctx.session, "onboarding.tz", tz=tz_label(profile.timezone, ctx.now))
        markup = kb.tz_confirm_keyboard(auto_url)
    profile.timezone_request = request
    if request is None:
        await ctx.ask(body, markup)
        return

    profile.prompt_message_id = None
    if ctx.lead:
        body, ctx.lead = f"{ctx.lead}\n\n{body}", None
    out = await ctx.send(body, markup)
    # Пока Telegram отправлял вопрос, другой апдейт мог закрыть его или выпустить новую ссылку.
    await ctx.session.execute(
        update(UserProfile)
        .where(UserProfile.user_id == profile.user_id, UserProfile.timezone_request == request)
        .values(prompt_message_id=out.message_id if out.ok else None, timezone_request=request if out.ok else None)
    )
    await ctx.session.commit()


async def tz_summary(ctx: Ctx) -> str:
    return await text(ctx.session, "onboarding.tz_done", tz=tz_label(ctx.profile.timezone, ctx.now))


async def on_timezone(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    if callback.message is None:
        await callback.answer()
        return
    ctx = await make_ctx(bot, session, db_user, callback.message.chat.id, clock, settings, lock=True)
    mid = callback.message.message_id
    action = (callback.data or "").removeprefix(kb.CB_TZ_ONBOARDING)
    if not _guard(ctx.profile, "timezone") or (
        ctx.profile.timezone_request and ctx.profile.prompt_message_id != mid
    ):
        await callback.answer()
        return
    if action == "keep":
        await finish_step(ctx, "mode", mid, await tz_summary(ctx))
    elif action == "change":
        ctx.profile.timezone_request = None
        await ctx.show_in(mid, await text(session, "onboarding.tz_pick"), kb.timezone_keyboard(kb.CB_TZ_ONBOARDING))
    elif action == "other":
        ctx.profile.timezone_request = None
        ctx.profile.awaiting_input = "timezone"
        await ctx.show_in(mid, await text(session, "onboarding.tz_other"))
    elif action.startswith("pick:") and action[5:].isdigit() and int(action[5:]) < len(TIMEZONES):
        ctx.profile.timezone = TIMEZONES[int(action[5:])][1]
        await finish_step(ctx, "mode", mid, await tz_summary(ctx))
    await callback.answer()


async def apply_timezone_text(ctx: Ctx, raw: str) -> None:
    """Ввод IANA-имени: принят → итог и следующий шаг; нет → ошибка правкой вопроса."""
    name = raw.strip()
    if not valid_timezone(name):
        await ctx.reject(
            await text(ctx.session, "onboarding.tz_other"), await text(ctx.session, "onboarding.bad_timezone"),
            kb.timezone_keyboard(kb.CB_TZ_ONBOARDING),
        )
        return
    ctx.profile.timezone = name
    await finish_step(ctx, "mode", ctx.profile.prompt_message_id, await tz_summary(ctx))


async def on_mode(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    if callback.message is None:
        await callback.answer()
        return
    ctx = await make_ctx(bot, session, db_user, callback.message.chat.id, clock, settings)
    code = (callback.data or "").removeprefix("ob:mode:")
    mode = MODE_BY_CODE.get(code)
    if not _guard(ctx.profile, "mode") or mode is None:
        await _resume(ctx)
    else:
        ctx.profile.checklist_mode = mode
        summary = await text(session, f"onboarding.mode_done_{code}")
        await finish_step(ctx, "time", callback.message.message_id, summary)
    await callback.answer()


async def validate_time(ctx: Ctx, raw: str, mode: str) -> tuple[time | None, str | None]:
    """Разбор и проверка диапазона: (время, None) или (None, текст ошибки)."""
    parsed = parse_time(raw)
    if parsed is None:
        return None, await text(ctx.session, "onboarding.bad_time")
    if not time_allowed(mode, parsed):
        return None, await text(ctx.session, "onboarding.time_out_of_range", range=time_range_text(mode))
    return parsed, None


async def apply_time_text(ctx: Ctx, raw: str) -> None:
    mode = ctx.profile.checklist_mode or MORNING
    parsed, error = await validate_time(ctx, raw, mode)
    if parsed is None:
        question = await text(ctx.session, "onboarding.time", range=time_range_text(mode))
        await ctx.reject(question, error or "")
        return
    ctx.profile.checklist_time = parsed
    key = "onboarding.time_evening" if mode == EVENING else "onboarding.time_morning"
    await finish_step(ctx, "goal_long", ctx.profile.prompt_message_id, await text(ctx.session, key, time=format_time(parsed)))


async def apply_goal_text(ctx: Ctx, raw: str) -> None:
    value = raw.strip()
    if not value:
        return
    step = ctx.profile.onboarding_step
    if step not in ("goal_long", "goal_short"):
        return
    if len(value) > GOAL_MAX_LEN:
        question = await text(ctx.session, f"onboarding.{step}")
        await ctx.reject(question, await text(ctx.session, "onboarding.goal_too_long"), kb.skip_keyboard())
        return
    if step == "goal_long":
        ctx.profile.goal_long = value  # хранится как есть, экранируется при показе
    else:
        ctx.profile.goal_short = value
    summary = await text(ctx.session, f"onboarding.{step}_done", goal=value)
    await finish_step(ctx, "goal_short" if step == "goal_long" else "tasks", ctx.profile.prompt_message_id, summary)


async def on_skip(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings
) -> None:
    if callback.message is None:
        await callback.answer()
        return
    ctx = await make_ctx(bot, session, db_user, callback.message.chat.id, clock, settings)
    step = ctx.profile.onboarding_step
    if ctx.profile.onboarding_completed_at is None and step in ("goal_long", "goal_short"):
        summary = await text(session, f"onboarding.{step}_skipped")
        await finish_step(ctx, "goal_short" if step == "goal_long" else "tasks", callback.message.message_id, summary)
    else:
        await _resume(ctx)
    await callback.answer()


# --- карточки заданий --------------------------------------------------------------------------------

def _times_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "раз"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return "раза"
    return "раз"


def goal_phrase(snap: dict) -> str:
    if snap["cadence"] == "daily":
        return f"{snap['target_per_week']} из 7 дней"
    choices = snap.get("target_choices")
    if choices:
        return f"{' или '.join(map(str, choices))} {_times_word(choices[-1])} в неделю"
    return f"{snap['target_per_week']} {_times_word(snap['target_per_week'])} в неделю"


def ready_label(a: Assignment) -> str:
    """«Готово · 2 из 3» (выбрано из нужного); если выбрано больше нужного — «Готово · выбрано 4»."""
    chosen, need = len(a.planned_weekdays or []), asg.week_target(a)
    return f"Готово · выбрано {chosen}" if chosen > need else f"Готово · {chosen} из {need}"


def card_keyboard(a: Assignment) -> InlineKeyboardMarkup | None:
    step = a.setup_step
    if step == "variant":
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Основное задание", callback_data=f"as:{a.id}:v:{MAIN_VARIANT}")],
            [InlineKeyboardButton(text="Альтернативное задание", callback_data=f"as:{a.id}:v:{ALTERNATIVE_VARIANT}")],
        ])
    if step == "frequency":
        snap = a.level_snapshot
        rows = []
        buttons = []
        for n in asg.frequency_options(a):
            if snap["cadence"] == "weekly":
                label = f"{n} {_times_word(n)} в неделю"
            else:
                label = f"{n} — цель" if n == snap["target_per_week"] else str(n)
            buttons.append(InlineKeyboardButton(text=label, callback_data=f"as:{a.id}:f:{n}"))
        rows.append(buttons)
        rows.append([InlineKeyboardButton(text="Уже делаю это", callback_data=f"as:{a.id}:ad")])
        return InlineKeyboardMarkup(inline_keyboard=rows)
    if step == "days":
        chosen = set(a.planned_weekdays or [])
        days = [
            InlineKeyboardButton(text=f"{'✅ ' if i in chosen else ''}{label}", callback_data=f"as:{a.id}:d:{i}")
            for i, label in enumerate(DAY_LABELS)
        ]
        rows = [days[:4], days[4:], [InlineKeyboardButton(text=ready_label(a), callback_data=f"as:{a.id}:ok")]]
        label = "✅ Уже делаю это" if a.already_doing else "Уже делаю это"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"as:{a.id}:ad")])
        return InlineKeyboardMarkup(inline_keyboard=rows)
    if step == "prep":
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Сделано", callback_data=f"as:{a.id}:pd"),
            InlineKeyboardButton(text="Пропустить", callback_data=f"as:{a.id}:pl"),
        ]])
    return None


CARD_KEYS = [
    "onboarding.card", "onboarding.card_tip", "onboarding.card_checkpoint", "onboarding.already_hint",
    "onboarding.days_already", "onboarding.days_already_hint", "onboarding.freq_daily", "onboarding.freq_weekly", "onboarding.days_daily", "onboarding.days_weekly",
    "onboarding.param_wake_window_start", "onboarding.param_generic", "onboarding.prep",
]


async def card_text(session: AsyncSession, a: Assignment, direction: Direction, *, full: bool) -> str:
    """Текст карточки на текущем шаге. full — с описанием задания (при показе карточки), иначе компактно."""
    snap = a.level_snapshot
    step = a.setup_step
    if step == "variant":
        options = snap[VARIANT_OPTIONS]
        parts = [f"{direction.emoji} <b>{html.escape(direction.title)}</b>\nВыбери задание на новый уровень."]
        for key, label in ((MAIN_VARIANT, "Основное"), (ALTERNATIVE_VARIANT, "Альтернативное")):
            option = options[key]
            task = option["task_text"]
            preview = task if len(task) <= 1000 else f"{task[:999]}…"
            parts.append(
                f"<b>{label} · {html.escape(option['title'])}</b>\n{html.escape(preview)}\nЦель — {goal_phrase(option)}."
            )
        return "\n\n".join(parts)
    t = await load_texts(session, CARD_KEYS)
    head = f"{direction.emoji} <b>{html.escape(direction.title)}: {html.escape(snap['title'])}</b>"
    if step == "frequency":
        prompt = render(t["onboarding.freq_weekly"]) if snap["cadence"] == "weekly" else render(
            t["onboarding.freq_daily"], target=snap["target_per_week"])
        if a.target_per_week is None:
            prompt = "Выбери цель уровня."
        elif snap["cadence"] == "weekly":
            prompt = f"С какой частоты начнёшь? Цель уровня — {a.target_per_week} в неделю."
        prompt += f"\n\n«Уже делаю это» — {html.escape(render(t['onboarding.already_hint']))}"
    elif step == "days":
        key = "onboarding.days_weekly" if snap["cadence"] == "weekly" else "onboarding.days_daily"
        prompt = render(t[key], need=asg.week_target(a))
        prompt += "\n\n" + render(t["onboarding.days_already" if a.already_doing else "onboarding.days_already_hint"])
    elif step == "params":
        param = asg.missing_required_params(a)[0]
        if param["key"] == "wake_window_start":
            prompt = render(t["onboarding.param_wake_window_start"],
                            duration=_duration_text((snap.get("rules") or {}).get("wake_window_minutes", 120)))
        else:
            prompt = render(t["onboarding.param_generic"], label=param["label"])
    elif step == "prep":
        prompt = render(t["onboarding.prep"], step=snap["prep_step_text"])
    else:
        prompt = ""
    if not full:
        return f"{head}\n\n{prompt}"
    extra = "".join(f"\n\n{html.escape(hint)}" for hint in asg.setup_hints(snap))
    tip = render(t["onboarding.card_tip"], tip=snap["prep_step_text"]) if snap.get("prep_step_text") else ""
    goal_snapshot = snap if a.target_per_week is None else {
        **snap, "target_choices": None, "target_per_week": a.target_per_week,
    }
    checkpoint = render(t["onboarding.card_checkpoint"], goal=goal_phrase(goal_snapshot))
    body = render(
        t["onboarding.card"], task=snap["task_text"], why=snap["why_text"],
        raw={"head": head, "tip": tip, "checkpoint": checkpoint, "extra": extra},
    )
    return f"{body}\n\n{prompt}"


async def present_card(
    ctx: Ctx, a: Assignment, *, edit_message_id: int | None = None, show_details: bool = False,
) -> None:
    """Показывает карточку на её шаге: новым сообщением (с описанием) или правкой существующего (компактно)."""
    direction = await ctx.session.get(Direction, a.direction_code)
    assert direction is not None
    ctx.profile.awaiting_input = (
        f"param:{a.id}:{asg.missing_required_params(a)[0]['key']}" if a.setup_step == "params" else None
    )
    body = await card_text(ctx.session, a, direction, full=edit_message_id is None or show_details)
    markup = card_keyboard(a)
    if edit_message_id is None:
        await ctx.ask(body, markup)
    else:
        ctx.profile.prompt_message_id = edit_message_id  # карточка — это и есть открытый вопрос параметра
        await ctx.session.commit()
        if not (await edit_text(ctx.bot, ctx.chat_id, edit_message_id, body, markup)).ok:
            # правка не удалась: карточка уходит новым сообщением, уже с описанием
            await ctx.ask(await card_text(ctx.session, a, direction, full=True), markup)


async def continue_tasks(ctx: Ctx, *, intro: bool = False) -> None:
    """Следующая ненастроенная карточка; когда все три активны — финал."""
    active = {a.direction_code for a in await asg.active_assignments(ctx.session, ctx.user.id)}
    if intro:
        await ctx.say("onboarding.tasks_intro")
    directions = await ctx.session.scalars(select(Direction.code).order_by(Direction.position))
    for direction in directions:
        if direction in active:
            continue
        await asg.lock_catalog_direction(ctx.session, direction)
        a = await ctx.session.scalar(select(Assignment).where(
            Assignment.user_id == ctx.user.id, Assignment.direction_code == direction,
            Assignment.status == "setup",
        ))
        if a is None:
            levels = await asg.first_levels(ctx.session, direction=direction)
            if not levels:
                continue
            a = await asg.create_setup_assignment(ctx.session, ctx.user.id, levels[0])
        await present_card(ctx, a)
        return
    await finish_onboarding(ctx)


async def card_done_text(session: AsyncSession, a: Assignment) -> str:
    """Итог карточки: что настроено (задание, частота и дни, параметры, судьба подготовительного шага)."""
    snap = a.level_snapshot
    keys = [
        "onboarding.card_done", "onboarding.card_done_freq", "onboarding.card_done_already",
        "onboarding.card_done_plan", "onboarding.card_done_wake_window", "onboarding.card_done_param",
        "onboarding.card_done_prep_done", "onboarding.card_done_prep_skipped",
    ]
    t = await load_texts(session, keys)
    lines = [render(t["onboarding.card_done"], title=snap["title"])]
    if a.already_doing:
        freq = render(t["onboarding.card_done_already"])
    else:
        n = asg.week_target(a)
        freq = render(t["onboarding.card_done_freq"], n=n, times=_times_word(n))
    days = ", ".join(DAY_LABELS[d] for d in sorted(a.planned_weekdays or []))
    lines.append(render(t["onboarding.card_done_plan"], freq=freq, days=days))
    for param in snap["required_params"]:
        raw = (a.params or {}).get(param["key"])
        if not raw or not param.get("required"):
            continue
        value = format_time(parse_time(raw))
        if param["key"] == "wake_window_start":
            lines.append(render(t["onboarding.card_done_wake_window"], time=value))
        else:
            lines.append(render(t["onboarding.card_done_param"], label=param["label"], time=value))
    if snap.get("prep_step_text"):
        lines.append(t["onboarding.card_done_prep_done" if a.prep_step_done_at else "onboarding.card_done_prep_skipped"])
    return "\n".join(lines)


async def _after_change(ctx: Ctx, a: Assignment, message_id: int | None) -> bool:
    """После изменения карточки: завершить, если дошли до конца (итог правкой), иначе перерисовать.

    True — карточка онбординга завершена и нужна следующая (её показывает вызывающий после удаления ввода).
    Карточка нового уровня (после онбординга) становится scheduled: итог с пометкой о старте, чек-листы
    перерисовываются, следующая карточка онбординга не нужна.
    """
    result = await asg.finish_card(ctx.session, a, now=ctx.now)
    if result is None:
        await present_card(ctx, a, edit_message_id=message_id)
        return False
    body = await card_done_text(ctx.session, a)
    if result.status != "scheduled":
        await ctx.settle(message_id, body)
        return True
    start_key = "progress.card_started_now" if result.applied_now else "progress.card_started_next"
    await ctx.settle(message_id, f"{body}\n\n{await text(ctx.session, start_key)}")
    for checklist_id in result.redraw_checklist_ids:
        await redraw_checklist(ctx.bot, ctx.session, checklist_id, ctx.now)
    return False


async def on_assignment(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, session_factory: async_sessionmaker[AsyncSession],
    db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    if callback.message is None:
        await callback.answer()
        return
    parts = (callback.data or "").split(":")
    if len(parts) > 2 and parts[2] == "v":
        # В PostgreSQL id назначения — INTEGER. Не передаём в запрос произвольные строки или числа вне диапазона.
        raw_id = parts[1]
        if (
            len(parts) != 4 or not 1 <= len(raw_id) <= 10
            or not raw_id.isascii() or not raw_id.isdecimal() or not 0 < int(raw_id) <= 2**31 - 1
        ):
            await callback.answer()
            return
    if len(parts) > 2 and parts[2] == "pd":  # +20 очков: порядок блокировок награды → назначение (как у закрытия недели)
        await get_rewards(session, db_user.id)
    try:
        a = await asg.get_owned_setup(session, db_user.id, int(parts[1]))  # владелец и статус setup
    except (asg.AssignmentError, ValueError, IndexError):
        await callback.answer()
        return
    ctx = await make_ctx(bot, session, db_user, callback.message.chat.id, clock, settings)
    action, arg = parts[2] if len(parts) > 2 else "", parts[3] if len(parts) > 3 else ""
    if action == "v":
        try:
            await asg.choose_variant(session, a, arg)
        except asg.AssignmentError:
            await callback.answer()
            return
        await present_card(ctx, a, edit_message_id=callback.message.message_id, show_details=True)
        await callback.answer()
        return
    alert: str | None = None
    try:
        if action == "f":
            await asg.choose_frequency(session, a, int(arg))
        elif action == "ad":
            await asg.mark_already_doing(session, a)
        elif action == "d":
            await asg.toggle_day(session, a, int(arg))
        elif action == "ok":
            await asg.confirm_days(session, a)
        elif action in ("pd", "pl"):
            await asg.answer_prep_step(session, a, done=action == "pd", now=ctx.now)
    except ValueError as exc:  # AssignmentError и неверные числа в callback
        code = getattr(exc, "code", "")
        if code in ("too_few", "not_exact"):
            key = "onboarding.days_too_few" if code == "too_few" else "onboarding.days_not_exact"
            alert = await text(session, key, need=asg.week_target(a))
            await session.commit()
            await callback.answer(alert, show_alert=True)
            return
        # устаревшая кнопка: просто показываем актуальное состояние карточки
    if await _after_change(ctx, a, callback.message.message_id):
        await continue_tasks(ctx)
    if action == "pd":  # +20 за подготовительный шаг: статус или достижение уходят сразу
        await session.commit()
        await flush_user_outbox(bot, session_factory, clock, db_user.id)
    await callback.answer()


async def apply_param_text(ctx: Ctx, raw: str, awaiting: str) -> None:
    """awaiting = param:<assignment_id>:<key>."""
    try:
        _, aid, key = awaiting.split(":", 2)
        a = await asg.get_owned_setup(ctx.session, ctx.user.id, int(aid))
    except (asg.AssignmentError, ValueError):
        ctx.profile.awaiting_input = None
        await ctx.session.commit()
        return
    parsed = parse_time(raw)
    if parsed is None:
        direction = await ctx.session.get(Direction, a.direction_code)
        assert direction is not None
        question = await card_text(ctx.session, a, direction, full=False)
        await ctx.reject(question, await text(ctx.session, "onboarding.bad_time"), card_keyboard(a))
        return
    try:
        await asg.set_param(ctx.session, a, key, parsed)
    except asg.AssignmentError:
        ctx.profile.awaiting_input = None
        await ctx.session.commit()
        return
    next_card = await _after_change(ctx, a, ctx.profile.prompt_message_id)
    await ctx.drop_user_message()
    if next_card:
        await continue_tasks(ctx)


# --- финал ---------------------------------------------------------------------------------------------

async def finish_onboarding(ctx: Ctx) -> None:
    p = ctx.profile
    if p.onboarding_completed_at is not None:
        await show_already_configured(ctx)
        return
    assert p.checklist_mode and p.checklist_time
    start = first_report_date(ctx.now, p.checklist_mode, p.checklist_time, p.timezone)
    if p.program_start_date is None:  # сохраняется один раз
        p.program_start_date = start
    start = p.program_start_date
    p.onboarding_completed_at = ctx.now
    p.onboarding_step = "done"
    p.awaiting_input = None
    await record_event(
        ctx.session, user_id=ctx.user.id, kind="onboarding_completed",
        event_key=f"onboarding_completed:{ctx.user.id}", occurred_at=ctx.now, payload={"program_start_date": start.isoformat()},
    )
    status = await get_access_status(ctx.session, ctx.user.id, now=ctx.now)
    plan = await next_checklist_plan(ctx.session, ctx.user.id, now=ctx.now) if status.is_active else None
    if plan is not None and slot_within_access(plan, status):
        body = await text(
            ctx.session, "onboarding.done", when=describe_slot(plan.slot, p.timezone, ctx.now, relative=True),
            report=format_report_date(plan.report_date),
        )
    else:
        access = await access_status_text(ctx.session, ctx.user.id, status, p.timezone, ctx.settings)
        body = f"Готово! Чек-лист, настройки и помощь — в меню внизу.\n\n{access}"
        if status.is_active:
            body += f"\n\n{NO_SLOT_BEFORE_END}"
    await ctx.send(body, reply_markup=kb.main_menu())


def _duration_text(minutes: int) -> str:
    """120 → «2 часа», 90 → «90 минут»."""
    if minutes % 60:
        return f"{minutes} минут"
    hours = minutes // 60
    return f"{hours} час" if hours == 1 else f"{hours} часа" if hours < 5 else f"{hours} часов"


def make_router() -> Router:
    router = Router(name="onboarding")
    router.callback_query.register(on_onboarding_start, F.data == kb.CB_ONBOARDING_START)
    router.callback_query.register(on_timezone, F.data.startswith(kb.CB_TZ_ONBOARDING))
    router.callback_query.register(on_mode, F.data.startswith("ob:mode:"))
    router.callback_query.register(on_skip, F.data == "ob:skip")
    router.callback_query.register(on_assignment, F.data.regexp(r"^as:\d+:"))
    return router
