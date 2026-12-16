"""Private Telegram interface for the shared food diary."""

import asyncio
import re
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from html import escape
from io import BytesIO
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from natrium.bot.diary_albums import AlbumCollector, AlbumKey
from natrium.bot.keyboards import BTN_DIARY
from natrium.clock import Clock
from natrium.config import Settings
from natrium.models import DiaryDraft, TelegramUser
from natrium.services import diary, diary_ai
from natrium.services.nutrition import activity, corrections, drafts, report_delivery, reports
from natrium.services.nutrition.meals import Item, portion_totals, scale_items
from natrium.services.users import get_profile, lock_telegram_user

MEALS = ("Завтрак", "Обед", "Ужин", "Перекус")
METRICS = diary_ai.METRICS
NAVIGATION_TTL = timedelta(minutes=30)
DENIED = "Дневник питания доступен при активном доступе к Натриуму."
STALE = "Эта кнопка устарела. Откройте /diary."
HABITS = "Сначала завершите текущий шаг настройки привычек, затем откройте /diary."
MANUAL = "Откройте дневник, нажмите «Добавить запись» и выберите «Вручную»."
REPORT_TIME = "Введите местное время отчёта в формате ЧЧ:ММ, от 08:00 до 22:59."


def _change(row: DiaryDraft, now: datetime, phase: str, **data) -> None:
    data.setdefault("last_message_id", (row.data or {}).get("last_message_id", 0))
    row.data = {**data, "phase": phase, "token": uuid4().hex}
    row.updated_at = now
    flag_modified(row, "updated_at")


def _current(row: DiaryDraft | None, now: datetime) -> bool:
    return row is not None and row.updated_at is not None and now - row.updated_at < NAVIGATION_TTL


def _button(row: DiaryDraft, label: str, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=label, callback_data=f"diary:{action}:{row.data['token']}")


def _goal_number(value: float) -> str:
    amount = Decimal(str(value))
    with localcontext() as context:
        context.prec = max(context.prec, amount.adjusted() + 3)
        rounded = amount.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    whole, fraction = format(rounded, ",.1f").split(".")
    whole = whole.replace(",", "\u00a0")
    return whole if fraction == "0" else f"{whole},{fraction}"


def _macros(values, *, goal: bool = False) -> str:
    numbers = (_goal_number(values[key]) if goal else f"{values[key]:.1f}".replace(".", ",") for key in METRICS)
    kcal, protein, fat, carbs = numbers
    return f"{kcal} ккал · Б {protein} г · Ж {fat} г · У {carbs} г"


def _screen_url(url: str, screen: str) -> str:
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "screen"]
    query.append(("screen", screen))
    return parts._replace(query=urlencode(query)).geturl()


def _product_line(item: Item) -> str:
    name = item.name if len(item.name) <= 120 else item.name[:119] + "…"
    marker = "≈ " if item.estimated else ""
    grams = (f"{item.grams:.1f}".removesuffix(".0") if item.grams >= 0.1 else f"{item.grams:.2g}")
    grams = grams.replace(".", ",")
    return f"• {escape(name)} · {marker}{grams} г"


PAGE_SIZE = 6
BOUND_PHASES = {"preview", "mass", "correct", "choose"}
CONFLICT = "Черновик или запись изменились. Перечитайте черновик перед повтором."
RETRY_INPUT = "После перечитывания можно повторно отправить исходное сообщение из чата."
LEGACY_NOTICE = "В дневнике были незавершённые формы. Продолжить перенесённую форму можно здесь, если она ещё доступна."


def _binding(draft: drafts.Draft) -> dict:
    return {"draft_id": draft.id, "version": draft.version}


def _matches(row: DiaryDraft, draft: drafts.Draft | None) -> bool:
    return draft is not None and _binding(draft) == {
        "draft_id": row.data.get("draft_id"), "version": row.data.get("version"),
    }


def _expected(row: DiaryDraft, draft: drafts.Draft | None) -> bool:
    return _matches(row, draft) if "draft_id" in row.data else draft is None


def _history_label(entry: diary.Entry) -> str:
    return f"{entry.date} · {entry.name[:35]}"


async def _history(
    session: AsyncSession, user_id: int, row: DiaryDraft, now: datetime,
    before: tuple[date, UUID] | None = None,
) -> None:
    entries = await diary.list_entries(
        session, user_id, start=date.min, end=date.max, before=before, limit=PAGE_SIZE + 1,
    )
    page = entries[:PAGE_SIZE]
    following = [page[-1].date, page[-1].id] if len(entries) > PAGE_SIZE else None
    _change(row, now, "history", entries=[
        {"id": entry.id, "revision": entry.revision, "label": _history_label(entry)}
        for entry in page
    ], following=following)


async def _view(
    message: Message, session: AsyncSession, user_id: int, row: DiaryDraft, now: datetime, settings: Settings,
    *, draft: drafts.Draft | None = None, notice: str = "",
    callback: CallbackQuery | None = None, feedback: str = "",
) -> None:
    phase = row.data["phase"]
    cancel = [_button(row, "Отмена", "cancel")]
    back = [_button(row, "К дневнику", "home")]
    if phase == "home":
        today = await diary.local_today(session, user_id, now)
        totals = dict.fromkeys(METRICS, 0.0)
        day = date.fromisoformat(today)
        for entry in await diary.list_entries(session, user_id, start=day, end=day):
            for key, amount in portion_totals(entry.items).items():
                totals[key] += amount
        body = f"<b>Дневник питания</b>\nСегодня, {today}\n{_macros(totals)}"
        target = await activity.for_day(
            session, user_id, day, day, daily_available=settings.nutrition_daily_enabled,
        )
        if target.mode == "daily" and target.baseGoals is not None:
            body += f"\nБазовая норма: {_macros(target.baseGoals.model_dump(), goal=True)}"
            body += f"\nПоправка за тренировки: +{target.bonusKcal} ккал"
        if target.goals is not None:
            body += f"\nНорма: {_macros(target.goals.model_dump(), goal=True)}"
        body += f"\n{escape(target.reason)}"
        keyboard = [
            [_button(row, "Изменить запись", "history")],
            [_button(row, "Отчёт о питании", "report")],
            [InlineKeyboardButton(text="Открыть дневник", web_app=WebAppInfo(url=settings.diary_url))],
            [InlineKeyboardButton(text="Настроить цели",
                                  web_app=WebAppInfo(url=_screen_url(settings.diary_url, "goals")))],
        ]
        keyboard.insert(0, [
            _button(row, "Продолжить черновик", "resume") if draft is not None
            else _button(row, "Добавить еду", "add")
        ])
        if row.data.get("legacy_notice"):
            notice = "\n".join(filter(None, (notice, LEGACY_NOTICE)))
    elif phase == "report":
        today = date.fromisoformat(await diary.local_today(session, user_id, now))
        report = await reports.snapshot(session, user_id, today, now)
        body = escape(report.text)
        keyboard = [
            [_button(row, "Обновить отчёт", "report")],
            [_button(row, "Вечерняя подписка", "reportsettings")],
            back,
        ]
    elif phase == "report_settings":
        subscription = await report_delivery.get_settings(session, user_id)
        enabled = subscription["enabled"]
        state = "включена" if enabled else "выключена"
        time = escape(subscription["time"])
        timezone = escape(subscription["timezone"])
        body = f"Вечерняя подписка {state}.\nМестное время отчёта: {time} ({timezone})."
        keyboard = [
            [_button(row, "Отключить" if enabled else "Включить", "reportoff" if enabled else "reporton")],
            [_button(row, "Изменить время", "reporttime")],
            [_button(row, "К отчёту", "report")],
            back,
        ]
    elif phase == "report_time":
        body = REPORT_TIME
        keyboard = [[_button(row, "К подписке", "reportsettings")], back]
    elif phase == "history":
        entries = row.data["entries"]
        body = "Выберите запись для исправления." if entries else "В дневнике пока нет записей."
        keyboard = [[_button(row, entry["label"], f"entry{i}")] for i, entry in enumerate(entries)]
        if row.data["following"]:
            keyboard.append([_button(row, "Более ранние записи", "older")])
        keyboard.append(back)
    elif phase == "meal":
        body = "Выберите приём пищи."
        keyboard = [[_button(row, meal, f"meal{i}") for i, meal in enumerate(MEALS[:2])],
                    [_button(row, meal, f"meal{i}") for i, meal in enumerate(MEALS[2:], start=2)], cancel]
    elif phase == "input":
        body = ("Опишите, что съели и сколько, текстом или голосом. Можно прислать одно фото с подписью "
                "или альбом из 2–3 фото. Короткое голосовое можно добавить ответом на фото "
                "альбома, пока идёт сбор вложений.")
        keyboard = [[_button(row, "Записать вручную", "manual")], cancel]
    elif phase == "busy":
        body = "Обрабатываю вложения и описание. Распознавание может занять до 75 секунд."
        keyboard = ([[_button(row, "Записать вручную", "manual")]] if row.data["resume"] == "input" else [])
        keyboard.append(cancel)
    elif phase == "conflict":
        body = CONFLICT
        keyboard = [[_button(row, "Перечитать черновик", "resume")], back]
    elif phase == "mass":
        body = "Введите новую массу всей порции в граммах, например 150 или 125,5."
        keyboard = [[_button(row, "К составу", "preview")], cancel]
    elif phase == "correct":
        body = f"{corrections.HELP}\nМожно отправить голосовое сообщение."
        keyboard = [[_button(row, "К составу", "preview")], cancel]
    elif phase == "choose":
        assert draft is not None and draft.entry.items is not None
        body = "Уточните, какой продукт изменить."
        keyboard = [
            [_button(row, f"{index + 1}. {draft.entry.items[index].name[:55]}"
                          f" · {draft.entry.items[index].grams:g} г", f"item{index}")]
            for index in row.data["choices"]
        ]
        keyboard.extend([[_button(row, "К составу", "preview")], cancel])
    else:
        assert draft is not None and draft.entry.items is not None
        entry = draft.entry
        composition = "\n".join(map(_product_line, entry.items))
        body = (f"<b>{escape(entry.name)}</b> · {entry.grams:g} г\n"
                f"{entry.meal}, {entry.date}\n{composition}\n{_macros(portion_totals(entry.items))}\n"
                "Проверьте состав и подтвердите запись.")
        keyboard = [
            [_button(row, "Сохранить", "save"), _button(row, "Изменить массу", "mass")],
            [_button(row, "Исправить состав", "correct")], cancel, back,
        ]
    if phase in {"home", "preview"}:
        keyboard.append([InlineKeyboardButton(text="Мои блюда",
                                              web_app=WebAppInfo(url=_screen_url(settings.diary_url, "dishes")))])
        keyboard.append([InlineKeyboardButton(text="Тренировки",
                                              web_app=WebAppInfo(url=_screen_url(settings.diary_url, "activity")))])
    await session.commit()
    if callback is not None:
        await callback.answer(feedback or None)
    if notice:
        body = f"{escape(notice)}\n\n{body}"
    await message.answer(body, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard))


async def _allowed(session: AsyncSession, user_id: int, now: datetime) -> bool:
    if await lock_telegram_user(session, user_id) is None:
        return False
    try:
        await diary.check_access(session, user_id, now)
    except PermissionError:
        return False
    return True


async def _habit_input(session: AsyncSession, user_id: int) -> bool:
    profile = await get_profile(session, user_id, lock=True)
    return bool(profile and profile.awaiting_input)


def _has_ai(settings: Settings) -> bool:
    return bool(settings.openai_api_key and settings.openai_api_key.get_secret_value().strip())


async def open_diary(
    message: Message, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    if message.chat.type != ChatType.PRIVATE:
        await session.commit()
        await message.answer("Откройте /diary в личном чате с ботом.")
        return
    user_id, now = db_user.id, clock.now()
    if not await _allowed(session, user_id, now):
        await session.commit()
        await message.answer(DENIED)
        return
    row = await session.get(DiaryDraft, user_id, with_for_update=True)
    if row is None:
        row = DiaryDraft(user_id=user_id)
        _change(row, now, "home")
        session.add(row)
    draft = await drafts.active(session, user_id, now)
    if not _current(row, now):
        _change(row, now, "home", legacy_notice=bool((row.data or {}).get("legacy_notice")))
    elif row.data["phase"] in BOUND_PHASES | {"conflict"}:
        if draft is None:
            _change(row, now, "home")
        else:
            _change(row, now, "preview", **_binding(draft))
    elif (
        row.data["phase"] in {"input", "meal", "busy", "history"}
        and draft is not None
        and not _matches(row, draft)
    ):
        _change(row, now, "preview", **_binding(draft))
    await _view(message, session, user_id, row, now, settings, draft=draft)


async def _callback_error(callback: CallbackQuery, session: AsyncSession, error: str, *, alert=False) -> None:
    await session.commit()
    await callback.answer(error, show_alert=alert)


async def _patch(
    session: AsyncSession, user_id: int, now: datetime, draft: drafts.Draft, items: list[Item],
) -> drafts.Draft:
    entry = diary.EntryWrite.model_validate({**draft.entry.model_dump(), "items": items})
    return await drafts.patch(session, user_id, now, str(uuid4()), draft.id, draft.version, entry)


async def on_callback(
    callback: CallbackQuery, session: AsyncSession, db_user: TelegramUser, clock: Clock, settings: Settings,
) -> None:
    message = callback.message
    if not isinstance(message, Message) or message.chat.type != ChatType.PRIVATE:
        await _callback_error(callback, session, "Откройте /diary в личном чате с ботом.", alert=True)
        return
    user_id, now = db_user.id, clock.now()
    if not await _allowed(session, user_id, now):
        await _callback_error(callback, session, DENIED, alert=True)
        return
    habits = await _habit_input(session, user_id)
    row = await session.get(DiaryDraft, user_id, with_for_update=True)
    if not _current(row, now):
        await _callback_error(callback, session, STALE)
        return
    _, action, token = (callback.data or "").split(":")
    if row.data["token"] != token:
        await _callback_error(callback, session, STALE)
        return
    phase = row.data["phase"]
    if habits and action not in {
        "home", "cancel", "manual", "resume", "preview", "history", "older",
        "report", "reportsettings", "reportoff", "reporton",
    }:
        await _callback_error(callback, session, HABITS, alert=True)
        return
    draft = await drafts.active(session, user_id, now)
    feedback, notice = "", ""
    try:
        if action == "home":
            _change(row, now, "home")
        elif action == "manual" and (phase == "input" or (phase == "busy" and row.data["resume"] == "input")):
            _change(row, now, "home")
            notice = MANUAL
        elif action == "resume" and phase in {"home", "conflict"}:
            if draft is None:
                _change(row, now, "home")
                notice = "Активного черновика больше нет."
            else:
                _change(row, now, "preview", **_binding(draft))
        elif action == "history" and phase == "home":
            await _history(session, user_id, row, now)
        elif action == "report" and phase in {"home", "report", "report_settings"}:
            _change(row, now, "report")
        elif action == "reportsettings" and phase in {"report", "report_time"}:
            _change(row, now, "report_settings")
        elif action in {"reporton", "reportoff"} and phase == "report_settings":
            subscription = await report_delivery.get_settings(session, user_id)
            await report_delivery.set_settings(session, user_id, action == "reporton", subscription["time"], now)
            _change(row, now, "report_settings")
        elif action == "reporttime" and phase == "report_settings":
            _change(row, now, "report_time", after=message.message_id)
        elif action == "older" and phase == "history" and row.data["following"]:
            day, entry_id = row.data["following"]
            await _history(session, user_id, row, now, (date.fromisoformat(day), UUID(entry_id)))
        elif phase == "history" and re.fullmatch(r"entry[0-5]", action):
            index = int(action[-1])
            if index >= len(row.data["entries"]):
                await _callback_error(callback, session, STALE)
                return
            ref = row.data["entries"][index]
            entries = await diary.list_entries(session, user_id, entry_id=UUID(ref["id"]))
            entry = entries[0] if entries else None
            if draft is not None or entry is None or entry.revision != ref["revision"]:
                raise drafts.Conflict
            draft = await drafts.create(session, user_id, now, str(uuid4()), entry)
            _change(row, now, "preview", **_binding(draft))
        elif action == "add" and phase == "home":
            if draft is not None:
                raise drafts.Conflict
            if not _has_ai(settings):
                await _callback_error(callback, session, diary_ai.UNAVAILABLE, alert=True)
                return
            _change(row, now, "meal")
        elif phase == "meal" and action in ("meal0", "meal1", "meal2", "meal3"):
            if draft is not None:
                raise drafts.Conflict
            _change(row, now, "input", meal=MEALS[int(action[-1])], after=message.message_id)
        elif action == "cancel" and phase not in {"home", "conflict", "history"}:
            if "draft_id" in row.data:
                if not _matches(row, draft):
                    raise drafts.Conflict
                await drafts.cancel(session, user_id, now, str(uuid4()), draft.id, draft.version)
                draft = None
            _change(row, now, "home")
        elif phase in BOUND_PHASES:
            if not _matches(row, draft):
                raise drafts.Conflict
            if action == "save" and phase == "preview":
                await drafts.confirm(session, user_id, now, str(uuid4()), draft.id, draft.version)
                draft = None
                feedback = "Запись сохранена."
                _change(row, now, "home")
            elif action in {"mass", "correct"} and phase == "preview":
                _change(row, now, action, **_binding(draft), after=message.message_id)
            elif action == "preview":
                _change(row, now, "preview", **_binding(draft))
            elif phase == "choose" and re.fullmatch(r"item(?:[0-9]|1[0-4])", action):
                index = int(action[4:])
                if index not in row.data["choices"]:
                    await _callback_error(callback, session, STALE)
                    return
                items = draft.entry.items
                correction = corrections.Correction(**row.data["correction"])
                changed = corrections.apply(items, items[index], correction)
                draft = await _patch(session, user_id, now, draft, changed)
                _change(row, now, "preview", **_binding(draft))
            else:
                await _callback_error(callback, session, STALE)
                return
        else:
            await _callback_error(callback, session, STALE)
            return
    except diary.EntryConflict:
        _change(row, now, "conflict")
        notice = "Если сохранённая запись изменилась, отмените старый черновик и снова выберите запись."
    except drafts.Conflict:
        _change(row, now, "conflict")
    except ValueError as exc:
        notice = str(exc)
    await _view(message, session, user_id, row, now, settings, draft=draft,
                callback=callback, feedback=feedback, notice=notice)


async def _input_draft(message: Message, session: AsyncSession, db_user: TelegramUser, clock: Clock):
    now = clock.now()
    allowed = await _allowed(session, db_user.id, now)
    if await _habit_input(session, db_user.id):
        return False
    row = await session.get(DiaryDraft, db_user.id, with_for_update=True)
    if not _current(row, now) or row.data["phase"] not in ("input", "mass", "correct", "report_time"):
        return False
    if row.data["phase"] == "report_time" and not message.text:
        return False
    if message.message_id <= max(row.data["after"], row.data.get("last_message_id", 0)):
        return False
    return {"navigation": row, "allowed": allowed, "diary_now": now}


class _MediaBuffer(BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > diary_ai.MAX_MEDIA_BYTES:
            raise ValueError
        return super().write(data)


async def _media(message: Message, bot: Bot) -> dict:
    for key, attachment in (("photo", message.photo[-1] if message.photo else None), ("voice", message.voice)):
        if attachment:
            if attachment.file_size and attachment.file_size > diary_ai.MAX_MEDIA_BYTES:
                raise ValueError("Размер вложения должен быть до 8 МиБ.")
            try:
                with _MediaBuffer() as buffer:
                    async with asyncio.timeout(15):
                        await bot.download(attachment, destination=buffer, timeout=15)
                    return {key: buffer.getvalue()}
            except (TelegramAPIError, TimeoutError, OSError, ValueError):
                raise ValueError("Не удалось загрузить вложение. Пришлите файл до 8 МиБ.") from None
    return {}


async def _input_media(
    message: Message, bot: Bot, album: tuple[Message, ...], reply_voice: Message | None,
) -> dict:
    if not album:
        return await _media(message, bot)
    parts = album + ((reply_voice,) if reply_voice is not None else ())
    downloaded = await asyncio.gather(*(_media(part, bot) for part in parts), return_exceptions=True)
    for result in downloaded:
        if isinstance(result, BaseException):
            raise result
    photos = [part["photo"] for part in downloaded[:len(album)]]
    media = {"photos": tuple(photos)} if len(photos) > 1 else {"photo": photos[0]}
    if reply_voice is not None:
        media.update(downloaded[-1])
    return media


def _album_group(message: Message) -> str | None:
    if message.media_group_id:
        return message.media_group_id
    reply = message.reply_to_message
    if (message.voice and reply and reply.photo and reply.chat.id == message.chat.id
            and reply.from_user and message.from_user and reply.from_user.id == message.from_user.id):
        return reply.media_group_id
    return None


async def _collect_album(
    message: Message, bot: Bot, session: AsyncSession, user_id: int, row: DiaryDraft,
    clock: Clock, settings: Settings, collector: AlbumCollector, group_id: str,
) -> None:
    loop = asyncio.get_running_loop()
    key: AlbumKey = (user_id, message.chat.id, group_id)
    album, full = collector.add(key, row.data["token"], message, loop.time())
    if album is None:
        await session.commit()
        if full:
            await message.answer("Сейчас альбомы перегружены. Можно описать еду текстом или записать вручную.")
        return
    try:
        await session.commit()
        await album.wait()
    finally:
        collector.close(key, loop.time())

    now = clock.now()
    allowed = await _allowed(session, user_id, now)
    row = await session.get(DiaryDraft, user_id, with_for_update=True, populate_existing=True)
    if not _current(row, now) or row.data["token"] != album.token:
        await session.commit()
        return
    if not allowed or await _habit_input(session, user_id):
        await session.commit()
        await message.answer(HABITS if allowed else DENIED)
        return
    row.data = {**row.data, "last_message_id": max(row.data.get("last_message_id", 0), album.last_message_id)}
    draft = await drafts.active(session, user_id, now)
    if not _expected(row, draft):
        _change(row, now, "conflict")
        await _view(message, session, user_id, row, now, settings, draft=draft, notice=RETRY_INPUT)
        return

    photos = tuple(part for _, part in sorted(album.photos.items()))
    voice = album.voice
    text = "\n".join(part.caption.strip() for part in photos if part.caption and part.caption.strip())
    error = ""
    if album.invalid:
        error = "Пришлите альбом только с фото. В одном альбоме может быть до 3 фото."
    elif not photos or (voice is not None and voice.reply_to_message.message_id not in album.photos):
        error = "Не удалось собрать альбом с голосовым. Пришлите фото с подписью или голосовое отдельно."
    elif len(text) > diary_ai.MAX_TEXT_LENGTH:
        error = "Сократите описание до 4000 символов."
    elif not _has_ai(settings):
        error = diary_ai.UNAVAILABLE
    if error:
        await _view(message, session, user_id, row, now, settings, notice=error)
        return
    await _network_input(message, bot, session, user_id, row, draft, now, clock, settings, text, None,
                         album=photos, reply_voice=voice, group_id=group_id)


def _resume_input(row: DiaryDraft, now: datetime) -> None:
    data = row.data
    context = {key: data[key] for key in ("after", "meal", "draft_id", "version") if key in data}
    _change(row, now, data["resume"], **context)


async def _pending(
    message: Message, session: AsyncSession, user_id: int, now: datetime, settings: Settings, token: str,
) -> tuple[DiaryDraft, drafts.Draft | None] | None:
    allowed = await _allowed(session, user_id, now)
    habits = allowed and await _habit_input(session, user_id)
    row = await session.get(DiaryDraft, user_id, with_for_update=True, populate_existing=True)
    if not _current(row, now) or row.data["token"] != token:
        await session.commit()
        return None
    if not allowed:
        _change(row, now, "home")
        await session.commit()
        await message.answer(DENIED)
        return None
    if habits:
        _resume_input(row, now)
        await session.commit()
        await message.answer(HABITS)
        return None
    draft = await drafts.active(session, user_id, now)
    if _expected(row, draft):
        return row, draft
    _change(row, now, "conflict")
    await _view(message, session, user_id, row, now, settings, draft=draft, notice=RETRY_INPUT)
    return None


async def _local_correction(
    session: AsyncSession, user_id: int, now: datetime, row: DiaryDraft, draft: drafts.Draft,
    command: corrections.Correction,
) -> drafts.Draft:
    items = draft.entry.items
    choices = corrections.candidates(items, command.target)
    if not choices:
        raise ValueError(corrections.UNKNOWN)
    if len(choices) > 1:
        _change(row, now, "choose", **_binding(draft), choices=choices, correction=asdict(command))
    else:
        changed = corrections.apply(items, items[choices[0]], command)
        draft = await _patch(session, user_id, now, draft, changed)
        _change(row, now, "preview", **_binding(draft))
    return draft


async def _network_input(
    message: Message, bot: Bot, session: AsyncSession, user_id: int, row: DiaryDraft,
    draft: drafts.Draft | None, now: datetime, clock: Clock, settings: Settings, text: str,
    command: corrections.Correction | None, *, album: tuple[Message, ...] = (),
    reply_voice: Message | None = None, group_id: str | None = None,
) -> None:
    kind = row.data["phase"]
    today = await diary.local_today(session, user_id, now) if kind == "input" else None
    context = {key: row.data[key] for key in ("after", "meal", "draft_id", "version") if key in row.data}
    _change(row, now, "busy", resume=kind, **context)
    token = row.data["token"]
    try:
        await _view(message, session, user_id, row, now, settings, draft=draft)
    except TelegramAPIError:
        # The token is already committed, even if Telegram lost the progress message.
        pass

    pending = await _pending(message, session, user_id, clock.now(), settings, token)
    if pending is None:
        return
    await session.commit()

    error = ""
    estimate = None
    try:
        media = await _input_media(message, bot, album, reply_voice)
    except ValueError as exc:
        media, error = {}, str(exc)
    now = clock.now()
    pending = await _pending(message, session, user_id, now, settings, token)
    if pending is None:
        return
    row, draft = pending
    if error:
        _resume_input(row, now)
        await _view(message, session, user_id, row, now, settings, draft=draft, notice=error)
        return
    try:
        reference = f"group/{group_id}" if group_id is not None else f"message/{message.message_id}"
        operation_id = str(uuid5(NAMESPACE_URL, f"natrium:diary:{user_id}/{message.chat.id}/{reference}"))
        await diary.reserve_analysis(session, user_id, now, operation_id=operation_id)
    except diary.AnalysisConflict:
        error = "Этот ввод уже был отправлен на распознавание."
    except PermissionError:
        error = DENIED
    except ValueError:
        error = "Дневной лимит распознаваний исчерпан."
    if error:
        await session.rollback()
        pending = await _pending(message, session, user_id, clock.now(), settings, token)
        if pending is None:
            return
        row, draft = pending
        _resume_input(row, now)
        await _view(message, session, user_id, row, now, settings, draft=draft, notice=error)
        return
    await session.commit()

    try:
        async with asyncio.timeout(diary_ai.OPERATION_TIMEOUT):
            if kind == "input":
                estimate = diary.Food.model_validate(await diary_ai.analyze(settings, text=text, **media))
            else:
                if "voice" in media:
                    command = corrections.parse(await diary_ai.transcribe(settings, media["voice"]))
                    if command.kind == "add":
                        pending = await _pending(message, session, user_id, clock.now(), settings, token)
                        if pending is None:
                            return
                        await session.commit()
                if command.kind == "add":
                    estimate = diary.Food.model_validate(await diary_ai.analyze_addition(settings, command.target))
    except TimeoutError:
        await session.rollback()
        error = "Распознавание не ответило вовремя. Можно записать еду вручную."
    except ValidationError:
        error = diary_ai.UNCLEAR
    except (ValueError, RuntimeError) as exc:
        error = str(exc)

    now = clock.now()
    pending = await _pending(message, session, user_id, now, settings, token)
    if pending is None:
        return
    row, draft = pending
    if error:
        _resume_input(row, now)
    else:
        try:
            if kind == "input":
                entry = diary.EntryWrite(id=str(uuid4()), date=today, meal=context["meal"],
                                         revision=0, **estimate.model_dump())
                draft = await drafts.create(session, user_id, now, str(uuid4()), entry)
                _change(row, now, "preview", **_binding(draft))
            elif command.kind == "add":
                changed = corrections.add(draft.entry.items, estimate)
                draft = await _patch(session, user_id, now, draft, changed)
                _change(row, now, "preview", **_binding(draft))
            else:
                draft = await _local_correction(session, user_id, now, row, draft, command)
        except (drafts.Conflict, diary.EntryConflict):
            _change(row, now, "conflict")
            error = RETRY_INPUT
        except ValueError as exc:
            error = str(exc)
            _resume_input(row, now)
    await _view(message, session, user_id, row, now, settings, draft=draft, notice=error)


async def on_input(
    message: Message, bot: Bot, navigation: DiaryDraft, allowed: bool, session: AsyncSession,
    db_user: TelegramUser, clock: Clock, settings: Settings, album_collector: AlbumCollector, diary_now: datetime,
) -> None:
    if not allowed:
        await session.commit()
        await message.answer(DENIED)
        return
    row = navigation
    user_id, now = db_user.id, diary_now
    phase = row.data["phase"]
    if phase == "report_time":
        subscription = await report_delivery.get_settings(session, user_id)
        try:
            await report_delivery.set_settings(session, user_id, subscription["enabled"], message.text.strip(), now)
        except ValueError:
            await _view(message, session, user_id, row, now, settings)
            return
        _change(row, now, "report_settings", last_message_id=message.message_id)
        await _view(message, session, user_id, row, now, settings)
        return
    group_id = _album_group(message)
    if phase == "input" and group_id is not None:
        await _collect_album(message, bot, session, user_id, row, clock, settings, album_collector, group_id)
        return
    if message.media_group_id:
        await session.commit()
        return
    draft = await drafts.active(session, user_id, now)
    row.data = {**row.data, "last_message_id": message.message_id}
    row.updated_at = now
    flag_modified(row, "updated_at")
    if not _expected(row, draft):
        _change(row, now, "conflict")
        await _view(message, session, user_id, row, now, settings, draft=draft, notice=RETRY_INPUT)
        return

    text = (message.text or message.caption or "").strip()
    command = None
    try:
        if len(text) > diary_ai.MAX_TEXT_LENGTH:
            raise ValueError("Сократите описание до 4000 символов.")
        if phase == "mass":
            grams = corrections.parse_mass(text)
            draft = await _patch(session, user_id, now, draft, scale_items(draft.entry.items, grams))
            _change(row, now, "preview", **_binding(draft))
        elif phase == "correct" and not message.voice:
            command = corrections.parse(text)
            if command.kind != "add":
                draft = await _local_correction(session, user_id, now, row, draft, command)
            else:
                if not _has_ai(settings):
                    raise ValueError(diary_ai.UNAVAILABLE)
        elif phase == "input":
            if not text and not message.photo and not message.voice:
                raise ValueError(diary_ai.UNCLEAR)
            if not _has_ai(settings):
                raise ValueError(diary_ai.UNAVAILABLE)
        elif not _has_ai(settings):
            raise ValueError(diary_ai.UNAVAILABLE)
    except (drafts.Conflict, diary.EntryConflict):
        _change(row, now, "conflict")
    except ValueError as exc:
        await session.commit()
        await message.answer(str(exc))
        return
    if row.data["phase"] == "input" or (row.data["phase"] == "correct" and (message.voice or command)):
        await _network_input(message, bot, session, user_id, row, draft, now, clock, settings, text, command)
        return
    notice = RETRY_INPUT if row.data["phase"] == "conflict" else ""
    await _view(message, session, user_id, row, now, settings, draft=draft, notice=notice)


def make_router() -> Router:
    router = Router(name="diary")
    collector = AlbumCollector()

    async def album_context(message: Message) -> dict:
        return {"album_collector": collector}

    router.message.register(open_diary, Command("diary"))
    router.message.register(open_diary, F.text == BTN_DIARY)
    router.callback_query.register(on_callback, F.data.regexp(r"^diary:[a-z0-9]+:[0-9a-f]{32}$"))
    router.message.register(
        on_input, F.chat.type == ChatType.PRIVATE,
        F.media_group_id | F.photo | F.voice | (F.text & ~F.text.startswith("/")),
        _input_draft, album_context,
    )
    return router




