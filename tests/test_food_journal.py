"""Дневник питания: чат, Mini App, фото, объявление об открытии, демо-кнопка и миграция 0025."""

import asyncio
import re
from datetime import date, timedelta
from itertools import count
from types import SimpleNamespace

import pytest
from aiogram.methods import (
    AnswerCallbackQuery, DeleteMessage, EditMessageText, SendMediaGroup, SendPhoto,
)
from aiogram.types import Chat, Document, Message, PhotoSize, ReplyKeyboardMarkup, Update
from alembic import command
from sqlalchemy import select, text

from natrium import diary_api
from natrium.bot import keyboards as kb
from natrium.cli import alembic_config
from natrium.models import Assignment, Level, UserProfile
from natrium.models.food_journal import FoodJournalEntry
from natrium.services import food_journal as fj
from natrium.services.admins import create_admin
from natrium.services.demo import DemoError, open_food_diary
from tests.factories import add_assignment, assignments_of, create_user, db_all, msk, outbox_of
from tests.telegram import command_update, forbidden, net_error, tg_user
from tests.test_admin_demo import PASSWORD, make_client, mark_demo
from tests.test_habit_api import authorization, habit_client, screen_get  # noqa: F401
from tests.test_progression import setup

DIARY = {"nutrition.food_diary": {}}
_message_ids = count(50_000)


def at(update: Update, moment) -> Update:
    return update.model_copy(update={"message": update.message.model_copy(update={"date": moment})})


def message_update(world, *, telegram_id=777, when=None, edited=False, message_id=None, chat=None, **fields) -> Update:
    user = tg_user(telegram_id)
    message_id = message_id or next(_message_ids)
    message = Message(message_id=message_id, date=when or world.clock.now(),
                      chat=chat or Chat(id=user.id, type="private"), from_user=user, **fields)
    return Update(update_id=next(_message_ids), **{"edited_message" if edited else "message": message})


def photo_update(world, file_id="meal", **fields) -> Update:
    size = PhotoSize(file_id=file_id, file_unique_id=file_id, width=20, height=20)
    return message_update(world, photo=[size], **fields)


async def feed(world, *updates):
    for update in updates:
        await world.dp.feed_update(world.bot, update)


async def say(world, value, **fields):
    await feed(world, message_update(world, text=value, **fields))


async def entries(world):
    return await db_all(world, FoodJournalEntry, order=FoodJournalEntry.message_id)


def buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def data_of(markup):
    return [b.callback_data for b in buttons(markup) if b.callback_data]


async def diary_user(world, **kwargs):
    return await create_user(world, levels=DIARY, **kwargs)


async def add_entry(world, uid, *, when, body="Суп", meal=None, photos=(), message_id=None):
    message_id = message_id or next(_message_ids)
    async with world.session_factory.begin() as session:
        for index, photo in enumerate(photos or [None]):
            await fj.add_entry(session, user_id=uid, message_id=message_id + index, sent_at=when, body=body,
                               timezone="Europe/Moscow", photo_id=photo, media_group_id=f"g{message_id}")
        if meal:
            await fj.set_meal(session, uid, message_id, meal)
    return message_id


# --- доступ и меню ------------------------------------------------------------------------------------

def test_habit_menu_layout():
    assert [[b.text for b in row] for row in kb.habit_menu().keyboard] == [
        ["📋 Чек-лист", "🎯 Мини-челленджи"], ["🍽 Дневник питания", "Открыть Натриум"],
    ]


async def test_locked_screen_names_level_and_keeps_menu(world):
    await setup(world, {"nutrition.vegetables": {}})
    for trigger in ("/diary", kb.BTN_DIARY, "/food суп"):
        if trigger.startswith("/"):
            await world.command(trigger)
        else:
            await say(world, trigger)
        reply = world.sends()[-1]
        assert "🔒 <b>Дневник питания пока закрыт</b>" in reply.text
        assert "Дневник откроется на уровне 7 в питании — «Пищевой дневник»" in reply.text
        assert "Сейчас у тебя уровень 1 из " in reply.text and "настройку" not in reply.text
        assert isinstance(reply.reply_markup, ReplyKeyboardMarkup)
    assert not await entries(world)


async def test_not_onboarded_locked_has_next_step_and_no_access_shows_status(world):
    await create_user(world, levels={}, onboarded=False)
    await world.command("/diary")
    assert "Сначала заверши настройку программы" in world.sends()[-1].text
    await create_user(world, telegram_id=778, levels=DIARY, access_days=None)
    await world.command("/diary", telegram_id=778)
    assert "Проверить доступ" == world.sends(778)[-1].reply_markup.inline_keyboard[0][0].text
    await feed(world, photo_update(world, telegram_id=778))
    assert "Проверить доступ" == world.sends(778)[-1].reply_markup.inline_keyboard[0][0].text
    assert not await entries(world)


async def test_locked_album_answered_once(world):
    await setup(world, {"nutrition.vegetables": {}})
    await asyncio.gather(*(
        world.dp.feed_update(world.bot, photo_update(world, f"p{i}", media_group_id="album")) for i in range(3)
    ))
    assert len(world.sends()) == 1 and "пока закрыт" in world.sends()[0].text
    await feed(world, photo_update(world, "single"), photo_update(world, "p9", media_group_id="other"))
    assert len(world.sends()) == 3


async def test_mini_app_locked_without_level_number_keeps_reason(world, habit_client):  # noqa: F811
    await setup(world, {"nutrition.vegetables": {}})
    async with world.session_factory.begin() as session:
        (await session.scalar(select(Level).where(Level.key == fj.LEVEL_KEY))).is_active = False
    [card] = (await screen_get(habit_client, authorization(777, world.clock.now()), page="diary"))["cards"]
    assert "level" not in card["view"]
    assert card["view"]["text"] == card["text"] and "Дневник откроется позже" in card["view"]["text"]


async def test_setup_scheduled_and_disabled_level_reasons(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == fj.LEVEL_KEY))
        session.add(Assignment(user_id=uid, direction_code="nutrition", level_id=level.id,
                               level_snapshot={"key": level.key, "title": level.title}, status="setup"))
    await world.command("/diary")
    assert "Настрой задание в «Моих заданиях»" in world.sends()[-1].text
    async with world.session_factory.begin() as session:
        a = await session.scalar(select(Assignment).where(Assignment.status == "setup"))
        a.status, a.starts_program_week = "scheduled", 4
    await world.command("/diary")
    assert "Откроется с началом недели 4." in world.sends()[-1].text
    async with world.session_factory.begin() as session:
        await session.delete(await session.scalar(select(Assignment).where(Assignment.status == "scheduled")))
        (await session.scalar(select(Level).where(Level.key == fj.LEVEL_KEY))).is_active = False
    await world.command("/diary")
    assert "Дневник откроется позже по программе питания." in world.sends()[-1].text and "уровне" not in world.sends()[-1].text


async def swap_levels(world, first, second):
    async with world.session_factory.begin() as session:
        a, b = [await session.scalar(select(Level).where(Level.key == key)) for key in (first, second)]
        one, two = a.position, b.position
        a.position = 1000
        await session.flush()
        b.position = one
        await session.flush()
        a.position = two


async def test_level_moved_below_current_is_open(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    async with world.session_factory() as session:
        assert (await fj.get_access(session, uid, world.clock.now())).state == "locked"
    await swap_levels(world, "nutrition.vegetables", fj.LEVEL_KEY)  # дневник стал первым, ученик на седьмом месте
    async with world.session_factory() as session:
        assert (await fj.get_access(session, uid, world.clock.now())).is_open
    await swap_levels(world, "nutrition.vegetables", fj.LEVEL_KEY)  # обратно: дневник снова впереди
    async with world.session_factory() as session:
        access = await fj.get_access(session, uid, world.clock.now())
    assert (access.state, access.level, access.current) == ("locked", 7, 1)


# --- запись -------------------------------------------------------------------------------------------

async def test_photo_question_meal_choice_card_and_retry(world):
    uid = await diary_user(world)
    update = photo_update(world, caption="Гречка <&>")
    await feed(world, update, update)
    (entry,) = await entries(world)
    assert (entry.user_id, entry.photo_ids, entry.body, entry.meal) == (uid, ["meal"], "Гречка <&>", None)
    assert entry.eaten_at == world.clock.now() and entry.report_date == date(2026, 12, 8)
    (reply,) = world.sends()
    assert reply.text == "Какой это приём пищи?\n\nГречка &lt;&amp;&gt;"
    assert reply.reply_parameters.message_id == update.message.message_id
    assert [len(row) for row in reply.reply_markup.inline_keyboard] == [2, 2, 1]
    assert all(len(d.encode()) <= 64 for d in data_of(reply.reply_markup))
    await world.press(f"fj:m:{entry.message_id}:lunch:q")
    edited = world.rec.sent(EditMessageText)[-1]
    assert edited.message_id == 500 and "✅ Записано" in edited.text and "🍲 <b>Обед</b> · сегодня, 12:00" in edited.text
    assert "Гречка" in edited.text and "следующим сообщением" not in edited.text
    assert [b.text for b in buttons(edited.reply_markup)] == ["✏️ Изменить", "📖 Дневник"]
    assert (await entries(world))[0].meal == "lunch"


async def test_album_is_one_entry_one_question_caption_from_any_photo(world):
    await diary_user(world)
    first = photo_update(world, "a", media_group_id="g1")
    second = photo_update(world, "b", media_group_id="g1", caption="Обед дома")
    third = photo_update(world, "c", media_group_id="g1")
    await asyncio.gather(*(world.dp.feed_update(world.bot, u) for u in (first, second, third, second, first)))
    (entry,) = await entries(world)
    assert entry.photo_ids == ["a", "b", "c"] and entry.body == "Обед дома"
    assert len(world.sends()) == 1


async def test_album_keeps_photo_order_when_updates_come_shuffled(world):
    await diary_user(world)
    album = [photo_update(world, file_id, media_group_id="g1") for file_id in ("z", "a", "z", "m")]
    for index in (2, 0, 3, 1, 2):  # последний апдейт — повтор
        await world.dp.feed_update(world.bot, album[index])
    (entry,) = await entries(world)
    assert entry.photo_ids == ["z", "a", "z", "m"]
    assert entry.photo_message_ids == [update.message.message_id for update in album]


async def test_concurrent_repeat_makes_one_entry(world):
    await diary_user(world)
    update = photo_update(world)
    await asyncio.gather(*(world.dp.feed_update(world.bot, update) for _ in range(4)))
    assert len(await entries(world)) == 1 and len(world.sends()) == 1


async def test_followup_text_becomes_caption_only_in_window(world):
    uid = await diary_user(world)
    await feed(world, photo_update(world))
    [asked] = world.rec.screen()
    world.clock.set(world.clock.now() + timedelta(minutes=29))
    await say(world, "Плов")
    [shown] = world.rec.screen()
    assert shown.id != asked.id and "Плов" in shown.text
    (entry,) = await entries(world)
    assert entry.body == "Плов"
    assert world.sends()[-1].text == "Какой это приём пищи?\n\nПлов"
    before = len(world.sends())
    await say(world, "ещё текст")  # подпись уже есть
    await feed(world, photo_update(world, "old"))
    world.clock.set(world.clock.now() + timedelta(minutes=31))
    await say(world, "поздно")
    assert [e.body for e in await entries(world)] == ["Плов", None]
    # вопрос к фото «old» и по общей подсказке на оба текста
    assert len(world.sends()) == before + 3
    assert [m.text.startswith("Тут я понимаю") for m in world.sends()[before:]] == [True, False, True]
    async with world.session_factory.begin() as session:
        (await session.get(UserProfile, uid)).awaiting_input = "settings:timezone"
    await feed(world, photo_update(world, "third"))
    await say(world, "Москва")
    assert (await entries(world))[-1].body is None
    assert "Открой приложение" in world.sends()[-1].text  # текст дошёл до прежнего обработчика


async def test_followup_after_meal_choice_shows_card_and_menu_button_is_not_caption(world):
    await diary_user(world)
    await feed(world, photo_update(world))
    (entry,) = await entries(world)
    [asked] = world.rec.screen()
    await world.press(f"fj:m:{entry.message_id}:dinner:q", message_id=asked.id)
    assert "Напиши следующим сообщением" in world.rec.sent(EditMessageText)[-1].text
    await say(world, kb.BTN_APP)
    await say(world, kb.BTN_DIARY)
    assert (await entries(world))[0].body is None
    await say(world, "Рыба")
    assert "✅ Записано" in world.sends()[-1].text and "Рыба" in world.sends()[-1].text
    assert asked.id in {m.message_id for m in world.rec.sent(DeleteMessage)}
    assert [m.text for m in world.rec.screen() if "✅ Записано" in m.text] == [world.sends()[-1].text]


async def test_edited_caption_and_group_edit_ignored(world):
    await diary_user(world)
    original = photo_update(world, caption="было")
    await feed(world, original)
    mid = original.message.message_id
    await feed(world, photo_update(world, message_id=mid, caption="стало", edited=True))
    assert (await entries(world))[0].body == "стало"
    group = Chat(id=-100, type="group")
    await feed(world, photo_update(world, message_id=mid, caption="чужое", edited=True, chat=group))
    assert (await entries(world))[0].body == "стало"
    assert "edited_message" in world.dp.resolve_used_update_types()


async def test_image_document_and_food_command(world):
    await diary_user(world)
    document = Document(file_id="d", file_unique_id="d", mime_type="image/png")
    await feed(world, message_update(world, document=document))
    assert "как фото" in world.sends()[-1].text
    await world.command("/food")
    assert world.sends()[-1].text.startswith("Напиши /food")
    await world.command("/food Овсянка")
    (entry,) = await entries(world)
    assert entry.body == "Овсянка" and entry.photo_ids == []
    assert world.sends()[-1].text == "Какой это приём пищи?\n\nОвсянка"
    await world.press(f"fj:x:{entry.message_id}")
    assert not await entries(world)


async def test_day_boundary_uses_profile_timezone(world):
    uid = await diary_user(world, tz="Asia/Vladivostok")
    world.clock.set(msk(2026, 12, 8, 23, 59, tz="Asia/Vladivostok"))
    await feed(world, photo_update(world))
    world.clock.set(msk(2026, 12, 9, 0, 1, tz="Asia/Vladivostok"))
    await feed(world, photo_update(world, "next"))
    assert [e.report_date for e in await entries(world)] == [date(2026, 12, 8), date(2026, 12, 9)]
    async with world.session_factory() as session:
        assert await fj.neighbor_days(session, uid, date(2026, 12, 9), date(2026, 12, 9)) == (date(2026, 12, 8), None)
        assert await fj.neighbor_days(session, uid, date(2026, 12, 8), date(2026, 12, 9)) == (None, date(2026, 12, 9))
        assert (await fj.neighbor_days(session, uid, date(2026, 12, 9), date(2026, 12, 11)))[1] == date(2026, 12, 11)


# --- экран дня и исправление --------------------------------------------------------------------------

async def test_day_screen_photos_text_navigation_and_replacement(world):
    uid = await diary_user(world)
    await add_entry(world, uid, when=msk(2026, 12, 7, 9, 0), body="вчера", meal="breakfast")
    await add_entry(world, uid, when=msk(2026, 12, 8, 14, 5), meal="lunch", body="<суп>",
                    photos=[f"p{i}" for i in range(10)])
    await add_entry(world, uid, when=msk(2026, 12, 8, 19, 0), body=None, photos=["last"])
    await world.command("/diary")
    [group] = world.rec.sent(SendMediaGroup)
    assert len(group.media) == 10 and group.media[0].caption == "🍲 Обед · 14:05\n&lt;суп&gt;"
    assert world.rec.sent(SendPhoto)[-1].caption == "❔ Приём не выбран · 19:00"
    day = world.sends()[-1]
    assert "<b>Сегодня, 8 декабря</b>" in day.text and "🍲 <b>Обед</b> · 14:05\n&lt;суп&gt;" in day.text
    assert "Без подписи" in day.text and day.text.index("Обед") < day.text.index("Приём не выбран")
    assert [b.text for b in buttons(day.reply_markup)] == [
        "← 7 декабря", "✏️ Исправить запись", "Открыть в приложении",
    ]
    assert "page=diary" in buttons(day.reply_markup)[-1].web_app.url
    old = [m.id for m in world.rec.screen()]
    await world.press("fj:d:2026-12-07")
    deleted = {m.message_id for m in world.rec.sent(DeleteMessage)}
    assert deleted == set(old) and len(old) == 12
    past = world.sends()[-1]
    assert "<b>Вчера, 7 декабря</b>" in past.text and "8 декабря →" in [b.text for b in buttons(past.reply_markup)]


async def test_empty_day_and_failed_photos_still_send_text(world):
    uid = await diary_user(world)
    await world.command("/diary")
    assert "Пока пусто" in world.sends()[-1].text
    await add_entry(world, uid, when=world.clock.now(), photos=["broken"])
    world.rec.fail_next(SendPhoto, net_error())
    await world.command("/diary")
    assert "Суп" in world.sends()[-1].text
    world.rec.fail_next(SendPhoto, forbidden())
    await world.command("/diary")
    assert "Суп" in world.sends()[-1].text


async def test_long_captions_fit_telegram_limits(world):
    uid = await diary_user(world)
    body = "🥦<&>" * 900
    for hour in range(9, 15):
        await add_entry(world, uid, when=msk(2026, 12, 8, hour), body=body, meal="snack", photos=[f"h{hour}"])
    await world.command("/diary")
    from html import unescape
    units = lambda value: len(value.encode("utf-16-le")) // 2  # noqa: E731
    [group] = world.rec.sent(SendMediaGroup)
    assert all(units(unescape(m.caption)) <= 1024 and m.caption.endswith("…") for m in group.media)
    day = world.sends()[-1].text
    assert units(unescape(day.replace("<b>", "").replace("</b>", ""))) <= 4096 and day.count("Перекус") == 6
    first = (await entries(world))[0]
    await world.press(f"fj:m:{first.message_id}:lunch:q")
    assert units(unescape(world.rec.sent(EditMessageText)[-1].text)) <= 4096


async def test_many_entries_still_fit(world):
    uid = await diary_user(world)
    for number in range(130):
        await add_entry(world, uid, when=msk(2026, 12, 8, 1) + timedelta(minutes=number), body="x" * 100)
    await world.command("/diary")
    plain = re.sub(r"</?b>", "", world.sends()[-1].text)
    assert len(plain) <= 4096 and "Ещё записей" in plain
    await world.press("fj:l:2026-12-08")
    assert len(buttons(world.rec.sent(EditMessageText)[-1].reply_markup)) <= 100


async def test_fix_entry_flow_redraws_screen_after_changes(world):
    uid = await diary_user(world)
    mid = await add_entry(world, uid, when=world.clock.now(), meal="lunch", photos=["a"])
    await world.command("/diary")
    photo, day = [m.id for m in world.rec.screen()]
    sends = len(world.sends())

    async def press(data, message_id=day):
        await world.press(data, message_id=message_id)
        return world.rec.sent(EditMessageText)[-1]

    view = await press("fj:l:2026-12-08")
    assert data_of(view.reply_markup) == [f"fj:e:{mid}:l", "fj:v:2026-12-08"]
    view = await press(f"fj:e:{mid}:l")
    assert "✓ 🍲 Обед" in [b.text for b in buttons(view.reply_markup)]
    view = await press(f"fj:m:{mid}:lunch:l")  # тот же приём: меню остаётся на месте
    assert len(world.sends()) == sends and not world.rec.sent(DeleteMessage)

    await world.press(f"fj:m:{mid}:snack:l", message_id=day)
    assert {m.message_id for m in world.rec.sent(DeleteMessage)} == {photo, day}
    assert world.rec.sent(SendPhoto)[-1].caption.startswith("🍎 Перекус")
    screen = world.rec.screen()
    assert len(screen) == 2 and "🍎 <b>Перекус</b>" in screen[-1].text

    day = screen[-1].id
    view = await press(f"fj:del:{mid}:l", day)
    assert view.text == "Удалить запись «Перекус · 12:00»?" and await entries(world)
    await world.press(f"fj:rm:{mid}:l", message_id=day)
    assert not await entries(world)
    [empty] = world.rec.screen()
    assert "Пока пусто" in empty.text
    view = await press("fj:v:2026-12-08", empty.id)
    assert "Пока пусто" in view.text


async def test_change_from_list_deletes_current_message_after_restart(world):
    uid = await diary_user(world)
    mid = await add_entry(world, uid, when=world.clock.now(), meal="lunch")
    await world.press(f"fj:rm:{mid}:l", message_id=500)  # состояния экрана нет
    assert [m.message_id for m in world.rec.sent(DeleteMessage)] == [500]
    assert "Пока пусто" in world.sends()[-1].text


async def test_card_edit_back_and_delete(world):
    uid = await diary_user(world)
    mid = await add_entry(world, uid, when=world.clock.now(), meal="lunch")
    await world.press(f"fj:e:{mid}:c")
    assert f"fj:b:{mid}" in data_of(world.rec.sent(EditMessageText)[-1].reply_markup)
    await world.press(f"fj:b:{mid}")
    assert "✅ Записано" in world.rec.sent(EditMessageText)[-1].text
    await world.press(f"fj:rm:{mid}:c")
    assert world.rec.sent(EditMessageText)[-1].text == "🗑 Запись удалена."


async def test_foreign_and_invalid_callbacks(world):
    uid = await diary_user(world)
    mid = await add_entry(world, uid, when=world.clock.now())
    await create_user(world, telegram_id=778, levels=DIARY)
    for data in (f"fj:m:{mid}:lunch:q", f"fj:x:{mid}", f"fj:rm:{mid}:c", f"fj:e:{mid}:l", "fj:x:999"):
        await world.press(data, telegram_id=778)
        assert world.rec.sent(AnswerCallbackQuery)[-1].text == "Этой записи уже нет."
    for data in ("fj:d:2026-13-40", "fj:l:0000-00-00", "fj:v:2026-02-30", "fj:m:1:soup:q", "fj:x:" + "9" * 30,
                 "foodjournal:5"):
        await world.press(data)
    (entry,) = await entries(world)
    assert entry.meal is None and len(world.sends()) == 0
    await create_user(world, telegram_id=779, levels={})
    await world.press(f"fj:x:{mid}", telegram_id=779)
    assert "пока закрыт" in world.sends(779)[-1].text and await entries(world)


# --- Mini App -----------------------------------------------------------------------------------------

async def test_mini_app_diary_pages(world, habit_client):  # noqa: F811
    uid = await diary_user(world)
    headers = authorization(777, world.clock.now())
    empty = await screen_get(habit_client, headers, page="diary")
    assert [c["view"]["type"] for c in empty["cards"]] == ["diary_day", "diary_empty"]
    assert empty["cards"][0]["view"] == {"type": "diary_day", "label": "Сегодня", "date": "8 декабря"}
    assert empty["hero"]["text"] == "Сегодня · записей нет"
    old = await add_entry(world, uid, when=msk(2026, 12, 6, 9), meal="breakfast", photos=["x", "y"])
    new = await add_entry(world, uid, when=msk(2026, 12, 8, 11), body=None, photos=["z"])
    today = await screen_get(habit_client, headers, page="diary")
    assert today["hero"] == {"type": "title", "title": "Дневник питания", "text": "Сегодня · 1 приём"}
    day, entry = today["cards"]
    assert day["view"]["prev"] == {"label": "6 декабря", "page": "diary", "target": "2026-12-06"}
    assert "next" not in day["view"]
    assert entry["view"] == {"type": "diary_entry", "emoji": "❔", "meal": "Приём не выбран", "time": "11:00",
                             "photos": [f"/api/diary/photo/{new}/0"], "unset": True}
    past = await screen_get(habit_client, headers, page="diary", target="2026-12-06")
    assert past["hero"]["text"] == "6 декабря · 1 приём"
    blank = await screen_get(habit_client, headers, page="diary", target="2026-12-07")
    assert blank["hero"]["text"] == "7 декабря · записей нет"
    assert past["cards"][0]["view"]["next"]["target"] == "2026-12-08"
    assert past["cards"][1]["view"]["photos"] == [f"/api/diary/photo/{old}/0", f"/api/diary/photo/{old}/1"]
    assert "unset" not in past["cards"][1]["view"] and past["cards"][1]["view"]["text"] == "Суп"
    for target in ("2026-12-09", "20261206", "2026-13-01", "abc"):
        response = await habit_client.get("/api/habits", headers=headers, params={"page": "diary", "target": target})
        assert response.status_code == 404
    home = await screen_get(habit_client, headers, page="home")
    assert not [c for c in home["cards"] if c.get("title") == "Пищевой дневник"]  # у дневника свой раздел
    assert "diary" in [link["page"] for link in home["cards"][-1]["view"]["links"]]


async def test_mini_app_locked_diary(world, habit_client):  # noqa: F811
    await setup(world, {"nutrition.vegetables": {}})
    data = await screen_get(habit_client, authorization(777, world.clock.now()), page="diary")
    assert data["hero"]["text"] == "Пока закрыт"
    [card] = data["cards"]
    view = card["view"]
    assert (view["type"], view["level"], view["current"], view["title"]) == ("diary_locked", 7, 1, "Пока закрыто")
    assert view["total"] >= 7
    assert view["text"] == fj.BENEFIT  # номера уровней карточка рисует сама
    assert "на уровне 7" in card["text"] and "уровень 1 из" in card["text"]
    assert view["open"] == {"label": "Посмотреть путь", "page": "path", "target": "nutrition"}
    home = await screen_get(habit_client, authorization(777, world.clock.now()), page="home")
    assert not [c for c in home["cards"] if c.get("title") == "Пищевой дневник"]
    assert "diary" in [link["page"] for link in home["cards"][-1]["view"]["links"]]


class FakeFiles:
    """Подмена Bot для маршрута фото."""

    def __init__(self, content=b"jpeg-bytes", error=None, size=None):
        self.content, self.error, self.size, self.asked = content, error, size, []

    def __call__(self, settings, *, timeout):
        assert timeout == 15
        return self

    def context(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get_file(self, file_id):
        self.asked.append(file_id)
        if self.error:
            raise self.error
        return SimpleNamespace(file_path="photos/1.jpg", file_size=self.size)

    async def download_file(self, path, destination, timeout):
        destination.write(self.content)


async def test_photo_route(world, habit_client, monkeypatch, caplog):  # noqa: F811
    uid = await diary_user(world)
    mid = await add_entry(world, uid, when=world.clock.now(), photos=["secret-file-id", "second"])
    await create_user(world, telegram_id=778, levels=DIARY)
    await create_user(world, telegram_id=779, levels={})
    fake = FakeFiles()
    monkeypatch.setattr(diary_api, "make_bot", fake)
    now = world.clock.now()

    async def get(path, telegram_id=777, headers=None):
        return await habit_client.get(path, headers=authorization(telegram_id, now) if headers is None else headers)

    response = await get(f"/api/diary/photo/{mid}/1")
    assert response.status_code == 200 and response.content == b"jpeg-bytes" and fake.asked == ["second"]
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["x-content-type-options"] == "nosniff" and response.headers["cache-control"] == "no-store"
    for path in (f"/api/diary/photo/{mid}/2", f"/api/diary/photo/{mid}/-1", "/api/diary/photo/999/0",
                 f"/api/diary/photo/{2**70}/0"):
        assert (await get(path)).status_code == 404
    assert (await get(f"/api/diary/photo/{mid}/0", 778)).status_code == 404
    assert (await get(f"/api/diary/photo/{mid}/0", 779)).status_code == 403
    assert (await get(f"/api/diary/photo/{mid}/0", headers={})).status_code == 401
    for broken in (FakeFiles(error=RuntimeError("secret-file-id 12345:fake-test-token")),
                   FakeFiles(content=b"x" * (diary_api.PHOTO_LIMIT + 1)), FakeFiles(size=diary_api.PHOTO_LIMIT + 1)):
        monkeypatch.setattr(diary_api, "make_bot", broken)
        response = await get(f"/api/diary/photo/{mid}/0")
        assert response.status_code == 502 and "secret" not in response.text
    assert "secret-file-id" not in caplog.text and "fake-test-token" not in caplog.text


# --- объявление и меню после настройки -----------------------------------------------------------------

async def test_announcement_once_with_morning_delay_and_menu(world):
    world.clock.set(msk(2026, 12, 8, 23, 30))
    uid = await create_user(world, levels={})
    async with world.session_factory.begin() as session:
        a = await add_assignment(session, uid, fj.LEVEL_KEY, now=world.clock.now())
        a.status = "closed"
    async with world.session_factory.begin() as session:
        await add_assignment(session, uid, fj.LEVEL_KEY, now=world.clock.now())
    [message] = await outbox_of(world, "food_journal_open")
    assert message.not_before == msk(2026, 12, 9, 8, 0) and "Открылся дневник питания" in message.body
    await world.tick(msk(2026, 12, 9, 8, 0))
    sent = next(c for c in world.sends() if "Открылся дневник" in c.text)
    assert isinstance(sent.reply_markup, ReplyKeyboardMarkup)
    assert [b.text for b in sent.reply_markup.keyboard[1]] == [kb.BTN_DIARY, kb.BTN_APP]


async def test_scheduled_level_announces_on_transition(world):
    from tests.factories import complete_card
    from natrium.services.assignments import create_next_assignment

    uid = await setup(world, {"nutrition.vegetables": {}})
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == fj.LEVEL_KEY))
        a = await create_next_assignment(session, uid, level)
    assert not await outbox_of(world, "food_journal_open")
    await complete_card(world, a.id)  # до первого чек-листа уровень ещё только назначен
    assert not await outbox_of(world, "food_journal_open")
    await world.tick(msk(2026, 12, 9, 8, 30))
    assert len(await outbox_of(world, "food_journal_open")) == 1


async def test_onboarding_finish_queues_menu(world, habit_client, clock):  # noqa: F811
    await create_user(world, levels={}, onboarded=False)
    async with world.session_factory.begin() as session:
        profile = await session.scalar(select(UserProfile))
        profile.onboarding_step = "tasks"
    for key in ("nutrition.vegetables", "sleep.wake_window_2h", "activity.walk_20"):
        async with world.session_factory.begin() as session:
            profile = await session.scalar(select(UserProfile))
            await add_assignment(session, profile.user_id, key, now=clock.now())
    from natrium.services.habit_actions import HabitContext
    from natrium.services.habit_setup import finish_onboarding

    for _ in range(2):
        async with world.session_factory.begin() as session:
            profile = await session.scalar(select(UserProfile))
            await finish_onboarding(HabitContext(session, profile, clock.now(), "s", "k", "onboarding", None))
    [message] = await outbox_of(world, "menu")
    await world.tick()
    [sent] = [c for c in world.sends() if c.text == message.body]
    assert isinstance(sent.reply_markup, ReplyKeyboardMarkup)


# --- демо ---------------------------------------------------------------------------------------------

def demo_settings(world):
    return world.settings.model_copy(update={"demo_mode": True})


async def open_demo(world, uid):
    from natrium.models import TelegramUser

    async with world.session_factory() as session:
        user = await session.get(TelegramUser, uid)
        user.is_demo = True
        message = await open_food_diary(session, user, world.clock.now(), demo_settings(world))
        await session.commit()
    return message


async def test_demo_opens_diary_midweek_without_reset(world):
    uid = await setup(world, None)
    await world.tick(msk(2026, 12, 8, 8, 30))
    await world.tick(msk(2026, 12, 9, 8, 30))
    checklist = (await world.checklists(uid))[-1]
    before = {a.direction_code: a.id for a in await assignments_of(world, uid, "active")}
    assert "переведён" in await open_demo(world, uid)
    active = {a.direction_code: a for a in await assignments_of(world, uid, "active")}
    assert active["nutrition"].level_snapshot["key"] == fj.LEVEL_KEY
    assert (active["sleep"].id, active["activity"].id) == (before["sleep"], before["activity"])
    line = next(line for line in await world.lines(checklist.id) if line.direction_code == "nutrition")
    assert line.assignment_id == active["nutrition"].id and "Пищевой дневник" in line.text
    [message] = await outbox_of(world, "food_journal_open")
    assert message.not_before == world.clock.now() and message.payload["redraw_checklist_ids"] == [checklist.id]
    edits = len(world.rec.sent(EditMessageText))
    await world.tick()
    assert any("Пищевой дневник" in e.text for e in world.rec.sent(EditMessageText)[edits:])
    assert any("Открылся дневник" in c.text for c in world.sends())
    assert "повторно" not in await open_demo(world, uid)
    assert len(await outbox_of(world, "food_journal_open")) == 2
    assert {a.direction_code: a.id for a in await assignments_of(world, uid, "active")}["nutrition"] \
        == active["nutrition"].id


async def test_demo_without_checklists_clears_waiting_assignments(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    async with world.session_factory.begin() as session:
        level = await session.scalar(select(Level).where(Level.key == "nutrition.protein"))
        session.add(Assignment(user_id=uid, direction_code="nutrition", level_id=level.id,
                               level_snapshot={"key": level.key, "title": level.title}, status="setup"))
    await open_demo(world, uid)
    rows = await assignments_of(world, uid)
    assert [(a.level_snapshot["key"], a.status) for a in rows] == [
        ("nutrition.vegetables", "closed"), (fj.LEVEL_KEY, "active"),
    ]
    await world.tick(msk(2026, 12, 9, 8, 30))
    [checklist] = await world.checklists(uid)
    assert "Пищевой дневник" in (await world.lines(checklist.id))[0].text


async def test_demo_errors(world):
    with pytest.raises(DemoError, match="онбординг"):
        await open_demo(world, await create_user(world, levels={}, onboarded=False))
    with pytest.raises(DemoError, match="доступ"):
        await open_demo(world, await create_user(world, telegram_id=778, access_days=None))
    uid = await create_user(world, telegram_id=779)
    async with world.session_factory.begin() as session:
        (await session.scalar(select(Level).where(Level.key == fj.LEVEL_KEY))).is_active = False
    with pytest.raises(DemoError, match="отключён"):
        await open_demo(world, uid)


async def test_demo_waits_for_week_summary(world):
    uid = await setup(world, {"nutrition.vegetables": {}})
    for day in range(8, 15):
        await world.tick(msk(2026, 12, day, 8, 30))
    last = (await world.checklists(uid))[-1]
    world.clock.set(last.deadline_at)
    with pytest.raises(DemoError, match="через минуту"):
        await open_demo(world, uid)
    await world.tick()
    await open_demo(world, uid)
    assert (await assignments_of(world, uid, "active"))[0].level_snapshot["key"] == fj.LEVEL_KEY


# --- миграция -----------------------------------------------------------------------------------------

async def test_0025_roundtrip_keeps_entries(database_url, engine, session_factory):
    cfg = alembic_config(database_url)
    try:
        await asyncio.to_thread(command.downgrade, cfg, "0024")
        async with engine.begin() as conn:
            uid = await conn.scalar(text(
                "INSERT INTO telegram_users (telegram_id, created_at, last_seen_at) VALUES (5, now(), now()) "
                "RETURNING id"))
            await conn.execute(text("INSERT INTO user_profiles (user_id, timezone) VALUES (:u, 'Asia/Vladivostok')"),
                               {"u": uid})
            await conn.execute(text(
                "INSERT INTO food_journal_entries (user_id, message_id, report_date, file_id, body) VALUES "
                "(:u, 1, '2026-12-01', 'f1', NULL), (:u, 2, '2026-12-02', NULL, 'суп')"), {"u": uid})
        await asyncio.to_thread(command.upgrade, cfg, "head")
        async with engine.connect() as conn:
            rows = (await conn.execute(text(
                "SELECT message_id, photo_ids, photo_message_ids, body, meal, eaten_at FROM food_journal_entries ORDER BY message_id"
            ))).all()
        assert [(r.message_id, r.photo_ids, r.photo_message_ids, r.body, r.meal) for r in rows] == [
            (1, ["f1"], [1], None, None), (2, [], [], "суп", None)]
        assert rows[0].eaten_at == msk(2026, 12, 1, 12, 0, tz="Asia/Vladivostok")
        await asyncio.to_thread(command.downgrade, cfg, "0024")
        async with engine.connect() as conn:
            rows = (await conn.execute(text(
                "SELECT file_id, body FROM food_journal_entries ORDER BY message_id"))).all()
        assert [tuple(r) for r in rows] == [("f1", None), (None, "суп")]
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


async def test_demo_button_over_admin_http(world, session_factory, clock):
    uid = await setup(world, None)
    async with session_factory.begin() as session:
        await create_admin(session, "anton", PASSWORD)
    await mark_demo(session_factory, uid)
    client, csrf = await make_client(session_factory, world.settings, clock, demo_mode=True)
    async with client:
        card = (await client.get(f"/users/{uid}/profile?section=demo")).text
        assert "Открыть пищевой дневник" in card and f'action="/users/{uid}/demo/food_diary"' in card
        assert "Перевести ученика на уровень «Пищевой дневник»?" in card
        assert (await client.post(f"/users/{uid}/demo/food_diary", data={})).status_code == 403
        response = await client.post(f"/users/{uid}/demo/food_diary", data={"csrf_token": csrf})
        assert response.status_code == 303
    nutrition = await assignments_of(world, uid, "active", direction="nutrition")
    assert nutrition[0].level_snapshot["key"] == fj.LEVEL_KEY
