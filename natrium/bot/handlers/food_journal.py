"""Дневник питания в чате: приём фото и текста, выбор приёма пищи, экран дня и исправление записей.

Перед каждым вызовом Telegram транзакция завершена: соединение с базой не ждёт сети.
"""

from asyncio import Lock
from datetime import date
from html import escape
from weakref import WeakValueDictionary

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Message
from sqlalchemy.ext.asyncio import AsyncSession

from natrium.bot import keyboards as kb
from natrium.bot.handlers.navigation import send_page
from natrium.bot.middlewares import NAVIGATION_BUTTONS
from natrium.bot.miniapp import web_app
from natrium.bot.telegram_io import (
    answer_callback, delete_message, edit_text, send_media_group, send_photo, send_text,
)
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import TelegramUser
from natrium.models.food_journal import FoodJournalEntry
from natrium.services import food_journal as fj
from natrium.services.schedule import local_today
from natrium.services.users import get_profile

FOOD_HINT = "Напиши /food и что было в приёме, например: /food овсянка с бананом. Фото еды просто отправь в чат."
QUESTION = "Какой это приём пищи?"
ADD_CAPTION = "Напиши следующим сообщением, что было в приёме, и я добавлю подпись."
GONE = "Этой записи уже нет."
MESSAGE_LIMIT, CAPTION_LIMIT = 4096, 1024
SCREEN_KEY = "fj_screen"  # id сообщений текущего экрана дневника
LOCKED_ALBUM_KEY = "fj_locked_album"
PROMPT_KEY = "fj_prompt"  # последнее сообщение с вопросом или карточкой и его запись
_screen_locks: WeakValueDictionary[StorageKey, Lock] = WeakValueDictionary()


def utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def clip(value: str, limit: int) -> str:
    """Обрезка по лимиту Telegram (он считается в UTF-16)."""
    if utf16_len(value) <= limit:
        return value
    value = value[:max(limit - 1, 0)]
    while value and utf16_len(value) > limit - 1:
        value = value[:-1]
    return value.rstrip() + "…"


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def when_text(entry: FoodJournalEntry, tz: str, today: date) -> str:
    day = entry.report_date
    label = fj.day_label(day, today).lower() if (today - day).days in (0, 1) else fj.short_date(day)
    return f"{label}, {fj.entry_time(entry, tz)}"


def question(entry: FoodJournalEntry) -> tuple[str, InlineKeyboardMarkup]:
    body = QUESTION
    if entry.body:
        body += "\n\n" + escape(clip(entry.body, MESSAGE_LIMIT - 100))
    mid = entry.message_id
    meals = [button(fj.meal_label(meal), f"fj:m:{mid}:{meal}:q") for meal in fj.MEALS]
    return body, InlineKeyboardMarkup(inline_keyboard=[
        meals[:2], meals[2:], [button("Не записывать", f"fj:x:{mid}")],
    ])


def card(entry: FoodJournalEntry, tz: str, today: date) -> tuple[str, InlineKeyboardMarkup]:
    emoji, meal = fj.meal_info(entry.meal)
    body = f"✅ Записано\n{emoji} <b>{meal}</b> · {when_text(entry, tz, today)}\n\n"
    body += escape(clip(entry.body, MESSAGE_LIMIT - 200)) if entry.body else ADD_CAPTION
    return body, InlineKeyboardMarkup(inline_keyboard=[[
        button("✏️ Изменить", f"fj:e:{entry.message_id}:c"),
        button("📖 Дневник", f"fj:d:{entry.report_date.isoformat()}"),
    ]])


def entry_menu(entry: FoodJournalEntry, tz: str, today: date, origin: str) -> tuple[str, InlineKeyboardMarkup]:
    emoji, meal = fj.meal_info(entry.meal)
    body = f"{emoji} <b>{meal}</b> · {when_text(entry, tz, today)}\n\n"
    body += escape(clip(entry.body, MESSAGE_LIMIT - 200)) if entry.body else "Без подписи"
    mid = entry.message_id
    meals = [
        button(("✓ " if key == entry.meal else "") + fj.meal_label(key), f"fj:m:{mid}:{key}:{origin}")
        for key in fj.MEALS
    ]
    back = f"fj:b:{mid}" if origin == "c" else f"fj:l:{entry.report_date.isoformat()}"
    return body, InlineKeyboardMarkup(inline_keyboard=[
        meals[:2], meals[2:],
        [button("🗑 Удалить", f"fj:del:{mid}:{origin}")],
        [button("← Назад", back)],
    ])


def day_title(day: date, today: date) -> str:
    return f"{fj.day_label(day, today)}, {fj.short_date(day)}"


def day_text(entries: list[FoodJournalEntry], day: date, today: date, tz: str) -> str:
    head = f"🍽 <b>Дневник питания</b>\n<b>{day_title(day, today)}</b>"
    if not entries:
        hint = (
            "Пока пусто. Пришли фото еды, можно с подписью, или напиши /food и текст."
            if day == today else "За этот день записей нет."
        )
        return f"{head}\n\n{hint}"
    shown, cap = len(entries), 1000
    while True:
        plain, rich = [], []
        for entry in entries[:shown]:
            emoji, meal = fj.meal_info(entry.meal)
            time = fj.entry_time(entry, tz)
            body = clip(entry.body, cap) if entry.body else "Без подписи"
            plain.append(f"{emoji} {meal} · {time}\n{body}")
            rich.append(f"{emoji} <b>{meal}</b> · {time}\n{escape(body)}")
        if shown < len(entries):
            tail = f"Ещё записей: {len(entries) - shown}. Они видны в приложении."
            plain.append(tail)
            rich.append(tail)
        if utf16_len("\n\n".join([head, *plain])) <= MESSAGE_LIMIT:
            return "\n\n".join([head, *rich])
        if cap > 40:
            cap //= 2
        else:
            shown -= 1


async def day_view(
    session: AsyncSession, user_id: int, day: date, today: date, tz: str, settings: Settings,
) -> tuple[list[FoodJournalEntry], str, InlineKeyboardMarkup]:
    entries = await fj.day_entries(session, user_id, day)
    previous, following = await fj.neighbor_days(session, user_id, day, today)
    nav = []
    if previous:
        nav.append(button(f"← {fj.short_date(previous)}", f"fj:d:{previous.isoformat()}"))
    if following:
        nav.append(button(f"{fj.short_date(following)} →", f"fj:d:{following.isoformat()}"))
    rows = [nav] if nav else []
    if day != today and following != today:
        rows.append([button("Сегодня", f"fj:d:{today.isoformat()}")])
    if entries:
        rows.append([button("✏️ Исправить запись", f"fj:l:{day.isoformat()}")])
    rows.append([InlineKeyboardButton(text="Открыть в приложении", web_app=web_app(settings.diary_url, "diary"))])
    return entries, day_text(entries, day, today, tz), InlineKeyboardMarkup(inline_keyboard=rows)


async def show_day(
    bot: Bot, chat_id: int, session: AsyncSession, user_id: int, day: date, today: date, tz: str,
    settings: Settings, state: FSMContext, *, replaced: int | None = None,
) -> None:
    """Новый экран дня вместо прежнего: фото альбомами, затем сообщение дня.

    replaced — сообщение, из которого пришли: удаляется, даже если после рестарта его нет в состоянии.
    """
    entries, body, markup = await day_view(session, user_id, day, today, tz, settings)
    await session.commit()
    photos = []
    for entry in entries:
        label = f"{fj.meal_label(entry.meal)} · {fj.entry_time(entry, tz)}"
        caption = label
        if entry.body:
            caption += "\n" + clip(entry.body, CAPTION_LIMIT - utf16_len(label) - 1)
        photos.extend((file_id, escape(caption)) for file_id in entry.photo_ids)
    async with _screen_locks.setdefault(state.key, Lock()):
        old = (await state.get_data()).get(SCREEN_KEY, [])
        for message_id in dict.fromkeys([*old, *([replaced] if replaced is not None else [])]):
            await delete_message(bot, chat_id, message_id)
        sent: list[int] = []
        for start in range(0, len(photos), 10):
            chunk = photos[start:start + 10]
            if len(chunk) == 1:
                outcome = await send_photo(bot, chat_id, chunk[0][0], chunk[0][1])
                ids = [outcome.message_id] if outcome.ok else []
            else:
                _, ids = await send_media_group(
                    bot, chat_id, [InputMediaPhoto(media=file_id, caption=caption) for file_id, caption in chunk],
                )
            sent.extend(ids)
        outcome = await send_text(bot, chat_id, body, markup)
        if outcome.ok and outcome.message_id is not None:
            sent.append(outcome.message_id)
        await state.update_data({SCREEN_KEY: sent})


async def send_prompt(
    bot: Bot, chat_id: int, entry: FoodJournalEntry, view: tuple[str, InlineKeyboardMarkup], reply_to: int,
    state: FSMContext,
) -> None:
    """Вопрос или карточка записи; id запоминается, чтобы следующая подпись не оставляла две карточки."""
    outcome = await send_text(bot, chat_id, *view, reply_to=reply_to)
    if outcome.ok:
        await state.update_data({PROMPT_KEY: {"message": outcome.message_id, "entry": entry.message_id}})


def locked_text(access: fj.Access) -> str:
    return "🔒 <b>Дневник питания пока закрыт</b>\n\n" + "\n\n".join(access.locked_reason())


async def refuse(
    message: Message, bot: Bot, session: AsyncSession, user: TelegramUser, clock: Clock, settings: Settings,
    access: fj.Access,
) -> None:
    if access.state == "no_access":
        await send_page(message, "home", session, user, clock, settings)
        return
    await session.commit()
    await send_text(bot, message.chat.id, locked_text(access), kb.habit_menu())


async def on_diary(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
    state: FSMContext,
) -> None:
    access = await fj.get_access(session, db_user.id, clock.now())
    if not access.is_open:
        await refuse(message, bot, session, db_user, clock, settings, access)
        return
    today = local_today(clock.now(), access.timezone)
    await show_day(bot, message.chat.id, session, db_user.id, today, today, access.timezone, settings, state)


async def on_food(
    message: Message, command: CommandObject, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock,
    settings: Settings, state: FSMContext,
) -> None:
    access = await fj.get_access(session, db_user.id, clock.now())
    if not access.is_open:
        await refuse(message, bot, session, db_user, clock, settings, access)
        return
    body = (command.args or "").strip()
    if not body:
        await session.commit()
        await send_text(bot, message.chat.id, FOOD_HINT)
        return
    entry, created = await fj.add_entry(
        session, user_id=db_user.id, message_id=message.message_id, sent_at=message.date, timezone=access.timezone,
        body=body,
    )
    await session.commit()
    if created:
        await send_prompt(bot, message.chat.id, entry, question(entry), message.message_id, state)


async def on_photo(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
    state: FSMContext,
) -> None:
    access = await fj.get_access(session, db_user.id, clock.now())
    group = message.media_group_id
    if not access.is_open:
        if group is not None:  # на альбом один ответ; апдейты ученика сериализует блокировка строки пользователя
            if (await state.get_data()).get(LOCKED_ALBUM_KEY) == group:
                return
            await state.update_data({LOCKED_ALBUM_KEY: group})
        await refuse(message, bot, session, db_user, clock, settings, access)
        return
    entry, created = await fj.add_entry(
        session, user_id=db_user.id, message_id=message.message_id, sent_at=message.date, timezone=access.timezone,
        body=message.caption, photo_id=message.photo[-1].file_id, media_group_id=group,
    )
    await session.commit()
    if created:
        await send_prompt(bot, message.chat.id, entry, question(entry), message.message_id, state)


async def on_image_file(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock,
) -> None:
    access = await fj.get_access(session, db_user.id, clock.now())
    await session.commit()
    if access.is_open:
        await send_text(bot, message.chat.id, "Отправь это изображение как фото, а не файлом, и я добавлю его в дневник.",
                        reply_to=message.message_id)


async def on_edited_photo(message: Message, session: AsyncSession, db_user: TelegramUser, clock: Clock) -> None:
    if (await fj.get_access(session, db_user.id, clock.now())).is_open:
        await fj.edit_caption(session, db_user.id, message.message_id, message.media_group_id, message.caption)


async def caption_wanted(message: Message, session: AsyncSession, db_user: TelegramUser, clock: Clock) -> bool:
    """Фильтр: текст пойдёт в подпись последней записи. Иначе он достаётся прежним обработчикам."""
    profile = await get_profile(session, db_user.id)
    if profile is None or profile.awaiting_input:
        return False
    if await fj.caption_target(session, db_user.id, message.date) is None:
        return False
    return (await fj.get_access(session, db_user.id, clock.now())).is_open


async def on_caption_text(
    message: Message, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, state: FSMContext,
) -> None:
    entry = await fj.attach_caption(session, db_user.id, message.text or "", message.date)
    if entry is None:
        raise SkipHandler
    access = await fj.get_access(session, db_user.id, clock.now())
    await session.commit()
    view = question(entry) if entry.meal is None else card(entry, access.timezone,
                                                           local_today(clock.now(), access.timezone))
    previous = (await state.get_data()).get(PROMPT_KEY)
    if previous and previous["entry"] == entry.message_id:
        await delete_message(bot, message.chat.id, previous["message"])
    await send_prompt(bot, message.chat.id, entry, view, message.message_id, state)


async def on_callback(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock,
    settings: Settings, state: FSMContext,
) -> None:
    message = callback.message
    if not isinstance(message, Message):
        await callback.answer()
        return
    access = await fj.get_access(session, db_user.id, clock.now())
    if not access.is_open:
        await session.commit()
        await answer_callback(callback)
        await refuse(message, bot, session, db_user, clock, settings, access)
        return
    tz = access.timezone
    today = local_today(clock.now(), tz)
    _, action, *args = (callback.data or "").split(":")
    chat_id, mid = message.chat.id, message.message_id

    if action in ("d", "l"):
        await session.commit()
        try:
            day = date.fromisoformat(args[0])
        except ValueError:
            await callback.answer(GONE)
            return
        await answer_callback(callback)
        if action == "d":
            await show_day(bot, chat_id, session, db_user.id, day, today, tz, settings, state)
            return
        await show_list(bot, chat_id, mid, session, db_user.id, day, today, tz, settings)
        return

    entry_id = int(args[0])
    changed = False
    if action == "m":
        before = await fj.get_entry(session, db_user.id, entry_id)
        changed = before is not None and before.meal != args[1]
        entry = await fj.set_meal(session, db_user.id, entry_id, args[1])
    elif action in ("x", "rm"):
        entry = await fj.delete_entry(session, db_user.id, entry_id)
    else:
        entry = await fj.get_entry(session, db_user.id, entry_id)
    await session.commit()
    if entry is None:
        await callback.answer(GONE)
        return
    await answer_callback(callback)
    open_diary = InlineKeyboardMarkup(inline_keyboard=[[
        button("📖 Открыть дневник", f"fj:d:{entry.report_date.isoformat()}"),
    ]])
    if action == "x":
        await edit_text(bot, chat_id, mid, "Не записываю.", open_diary)
    elif (action == "rm" and args[1] == "l") or (changed and args[2] == "l"):
        # Фото и подписи над сообщением устарели: экран дня рисуется заново.
        await show_day(
            bot, chat_id, session, db_user.id, entry.report_date, today, tz, settings, state, replaced=mid)
    elif action == "rm":
        await edit_text(bot, chat_id, mid, "🗑 Запись удалена.", open_diary)
    elif action == "del":
        label = f"{fj.meal_info(entry.meal)[1]} · {fj.entry_time(entry, tz)}"
        await edit_text(bot, chat_id, mid, f"Удалить запись «{label}»?", InlineKeyboardMarkup(inline_keyboard=[
            [button("Да, удалить", f"fj:rm:{entry_id}:{args[1]}")],
            [button("← Назад", f"fj:e:{entry_id}:{args[1]}")],
        ]))
    elif action == "e":
        await edit_text(bot, chat_id, mid, *entry_menu(entry, tz, today, args[1]))
    elif action == "m" and args[2] == "l":
        await edit_text(bot, chat_id, mid, *entry_menu(entry, tz, today, "l"))
    else:  # выбор приёма из вопроса или карточки и «← Назад» к карточке
        await edit_text(bot, chat_id, mid, *card(entry, tz, today))


async def show_list(
    bot: Bot, chat_id: int, message_id: int, session: AsyncSession, user_id: int, day: date, today: date, tz: str,
    settings: Settings,
) -> None:
    """Список записей дня в том же сообщении; если записей не осталось — пустой день."""
    entries, body, markup = await day_view(session, user_id, day, today, tz, settings)
    await session.commit()
    if entries:
        rows = [[button(
            clip(f"{fj.meal_label(e.meal)} · {fj.entry_time(e, tz)}" + (f" · {e.body}" if e.body else ""), 60),
            f"fj:e:{e.message_id}:l",
        )] for e in entries[-90:]]  # у Telegram не больше 100 кнопок
        rows.append([button("← Назад", f"fj:v:{day.isoformat()}")])
        body = f"<b>{day_title(day, today)}</b>\nКакую запись исправить?"
        markup = InlineKeyboardMarkup(inline_keyboard=rows)
    await edit_text(bot, chat_id, message_id, body, markup)


async def on_back_to_day(
    callback: CallbackQuery, bot: Bot, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    message = callback.message
    access = await fj.get_access(session, db_user.id, clock.now())
    if not isinstance(message, Message) or not access.is_open:
        await session.commit()
        await callback.answer()
        return
    try:
        day = date.fromisoformat((callback.data or "").removeprefix("fj:v:"))
    except ValueError:
        await session.commit()
        await callback.answer(GONE)
        return
    _, body, markup = await day_view(
        session, db_user.id, day, local_today(clock.now(), access.timezone), access.timezone, settings,
    )
    await session.commit()
    await answer_callback(callback)
    await edit_text(bot, message.chat.id, message.message_id, body, markup)


async def on_stale(callback: CallbackQuery, session: AsyncSession) -> None:
    await session.commit()
    await callback.answer("Эта кнопка устарела. Открой дневник: /diary")


def make_router() -> Router:
    router = Router(name="food_journal")
    router.message.register(on_diary, Command("diary"))
    router.message.register(on_diary, F.text == kb.BTN_DIARY)
    router.message.register(on_food, Command("food"))
    router.message.register(on_photo, F.photo)
    router.message.register(on_image_file, F.document.mime_type.startswith("image/"))
    router.message.register(
        on_caption_text, F.text, ~F.text.startswith("/"), ~F.text.in_(NAVIGATION_BUTTONS | {kb.BTN_APP}),
        caption_wanted,
    )
    router.edited_message.register(on_edited_photo, F.photo)
    day = r"\d{4}-\d{2}-\d{2}"
    router.callback_query.register(on_callback, F.data.regexp(
        rf"^fj:(?:[dl]:{day}|m:\d{{1,18}}:(?:breakfast|lunch|dinner|snack):[qcl]|[xb]:\d{{1,18}}"
        r"|(?:e|del|rm):\d{1,18}:[cl])$"
    ))
    router.callback_query.register(on_back_to_day, F.data.regexp(rf"^fj:v:{day}$"))
    router.callback_query.register(on_stale, F.data.regexp(r"^(?:fj|foodjournal):"))
    return router
