from urllib.parse import parse_qs, urlsplit

import pytest
from aiogram.methods import SendMessage
from sqlalchemy import func, select

from natrium.bot.app import build_dispatcher
from natrium.models import BotText, TelegramUser, UserProfile
from tests.factories import renew_access
from natrium.services.catalog import seed_catalog
from tests.telegram import callback_update, command_update, make_bot, tg_user


async def _setup(session_factory, clock, settings, seed=True):
    if seed:
        async with session_factory() as s:
            await seed_catalog(s)
            await s.commit()
    bot, rec = make_bot()
    dp = build_dispatcher(session_factory, clock, settings)
    return bot, rec, dp


async def _grant(session_factory, telegram_id, clock, key="k" * 20):
    async with session_factory() as s:
        uid = await s.scalar(select(TelegramUser.id).where(TelegramUser.telegram_id == telegram_id))
        await renew_access(s, uid, now=clock.now())
        await s.commit()


async def test_start_creates_user_once(session_factory, clock, settings):
    bot, rec, dp = await _setup(session_factory, clock, settings)
    user = tg_user()
    await dp.feed_update(bot, command_update("/start", user))
    clock.advance(minutes=5)
    await dp.feed_update(bot, command_update("/start", tg_user(username="anya_renamed")))

    async with session_factory() as s:
        assert await s.scalar(select(func.count()).select_from(TelegramUser)) == 1
        assert await s.scalar(select(func.count()).select_from(UserProfile)) == 1
        u = await s.scalar(select(TelegramUser))
        assert u.telegram_id == 777 and u.username == "anya_renamed"
        assert u.last_seen_at > u.created_at
        profile = await s.get(UserProfile, u.id)
        assert profile.timezone == "Europe/Moscow" and profile.checklist_mode is None

    sent = rec.sent(SendMessage)
    assert len(sent) == 2
    first = sent[0]
    assert "Доступ к программе пока не открыт" in first.text and "@natrium_test" in first.text
    buttons = [b.text for row in first.reply_markup.inline_keyboard for b in row]
    assert buttons == ["Проверить доступ"]
    assert "как работает бот" not in first.text.lower()


async def test_start_works_without_seed_using_fallback_texts(session_factory, clock, settings):
    bot, rec, dp = await _setup(session_factory, clock, settings, seed=False)
    await dp.feed_update(bot, command_update("/start", tg_user()))
    assert "Доступ к программе пока не открыт" in rec.sent(SendMessage)[0].text


@pytest.mark.parametrize("onboarded", [False, True])
@pytest.mark.parametrize("support_contact", [None, "@synthetic_support"])
async def test_start_shows_active_and_expired_status(session_factory, clock, settings, onboarded, support_contact):
    settings = settings.model_copy(update={"support_contact": support_contact})
    bot, rec, dp = await _setup(session_factory, clock, settings)
    await dp.feed_update(bot, command_update("/start", tg_user()))
    contact_hint = "напиши @synthetic_support." if support_contact else "напиши администратору программы."
    assert contact_hint in rec.sent(SendMessage)[-1].text
    await _grant(session_factory, 777, clock)  # 8 дек 09:00 UTC + 28 дн = 5 янв 12:00 МСК, последний день — 5 января
    ends_on = "5 января 2027"

    edited_status = "✅ Доступ открыт до {ends_on}.\n<b>Инструкция редактора</b>"
    async with session_factory.begin() as session:
        active = await session.get(BotText, "access.until")
        active.body = edited_status
        if onboarded:
            profile = await session.scalar(select(UserProfile))
            profile.onboarding_completed_at = clock.now()

    await dp.feed_update(bot, command_update("/checklist" if onboarded else "/start", tg_user()))
    active_message = rec.sent(SendMessage)[-1].text
    if onboarded:
        assert f"✅ Доступ открыт до {ends_on}" in active_message
        assert "<b>Инструкция редактора</b>" in active_message
    else:
        assert "Настрой программу в приложении" in active_message
    assert "UTC" not in active_message
    async with session_factory() as session:
        assert (await session.get(BotText, "access.until")).body == edited_status

    clock.advance(days=29)
    await dp.feed_update(bot, command_update("/start", tg_user()))
    text = rec.sent(SendMessage)[-1].text
    assert "Доступ на паузе" in text and "Прогресс сохранён" in text and ends_on not in text
    assert contact_hint in text
    [[button]] = rec.sent(SendMessage)[-1].reply_markup.inline_keyboard
    assert button.text == "Проверить доступ"
    assert parse_qs(urlsplit(button.web_app.url).query)["page"] == ["home" if onboarded else "onboarding"]


async def test_begin_without_access_shows_status(session_factory, clock, settings):
    bot, rec, dp = await _setup(session_factory, clock, settings)
    await dp.feed_update(bot, callback_update("start:begin", tg_user()))
    msg = rec.sent(SendMessage)[-1]
    assert "пока не открыт" in msg.text
    # прямой вызов онбординга без доступа тоже упирается в статус
    await dp.feed_update(bot, callback_update("onboarding:start", tg_user()))
    assert "пока не открыт" in rec.sent(SendMessage)[-1].text


async def test_begin_with_access_opens_onboarding_entry(session_factory, clock, settings):
    bot, rec, dp = await _setup(session_factory, clock, settings)
    await dp.feed_update(bot, command_update("/start", tg_user()))
    await _grant(session_factory, 777, clock)
    await dp.feed_update(bot, callback_update("start:begin", tg_user()))
    entry = rec.sent(SendMessage)[-1]
    button = entry.reply_markup.inline_keyboard[0][0]
    assert parse_qs(urlsplit(button.web_app.url).query)["page"] == ["onboarding"]


async def test_user_html_is_escaped_in_texts(session_factory, clock, settings):
    from natrium.services.texts import render

    assert render("до {ends_on}", ends_on="<b>x</b>") == "до &lt;b&gt;x&lt;/b&gt;"
    assert render("скобка { без ключа") == "скобка { без ключа"
