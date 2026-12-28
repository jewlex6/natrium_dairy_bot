from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from natrium.bot import keyboards as kb
from natrium.bot.miniapp import web_app
from natrium.models import DiaryDraft, TelegramUser, UserProfile
from natrium.services.access import get_access_status
from tests.factories import renew_access
from tests.factories import HABITS, authorization, create_user, habit_client, msk
from tests.telegram import text_update, tg_user


def app_pages(markup) -> set[str]:
    rows = getattr(markup, "inline_keyboard", None) or getattr(markup, "keyboard", None) or []
    return {
        parse_qs(urlsplit(button.web_app.url).query)["page"][0]
        for row in rows for button in row if button.web_app is not None
    }


def test_page_replaces_existing_parameter():
    url = web_app("https://app.example/habits?lang=ru&page=old&page=again&empty=#anchor", "tasks").url
    assert url == "https://app.example/habits?lang=ru&empty=&page=tasks#anchor"


async def test_start_controls_access_and_resumes_in_app(world):
    await world.command("/start")
    assert "Доступ к программе пока не открыт" in world.sends()[-1].text
    assert world.sends()[-1].reply_markup.inline_keyboard[0][0].text == "Проверить доступ"
    await world.press("start:begin")
    assert world.sends()[-1].reply_markup.inline_keyboard[0][0].text == "Проверить доступ"

    uid = await create_user(world, onboarded=False, levels={})
    for command in ("/start", "/app", "/help", "/checklist", "/settings"):
        await world.command(command)
        message = world.sends()[-1]
        [[button]] = message.reply_markup.inline_keyboard
        assert app_pages(message.reply_markup) == {"onboarding"}
        assert button.text == "Начать в приложении"
        assert "Чек-листы" in message.text and "в чат" in message.text
    async with world.session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        assert profile.onboarding_step is None
        profile.onboarding_step = "goal_short"
        profile.awaiting_input = "goal_short"
        profile.goal_long = "Спать лучше"

    await world.command("/start")
    markup = world.sends()[-1].reply_markup
    assert app_pages(markup) == {"onboarding"}
    assert markup.inline_keyboard[0][0].text == kb.BTN_RESUME_ONBOARDING
    for shortcut in (kb.BTN_SETTINGS, kb.BTN_CHECKLIST, kb.BTN_HOW):
        await world.dp.feed_update(world.bot, text_update(shortcut, tg_user()))
        markup = world.sends()[-1].reply_markup
        [[button]] = markup.inline_keyboard
        assert app_pages(markup) == {"onboarding"}
        assert button.text == kb.BTN_RESUME_ONBOARDING
    for callback in ("how:1", "how:6", "ob:skip", "ob:mode:evening", "start:begin", "onboarding:start", "st:rem"):
        await world.press(callback)
        markup = world.sends()[-1].reply_markup
        [[button]] = markup.inline_keyboard
        assert app_pages(markup) == {"onboarding"}
        assert button.text == kb.BTN_RESUME_ONBOARDING
    assert not world.rec.sent(EditMessageText)
    await world.dp.feed_update(world.bot, text_update("Новая цель", tg_user()))
    assert app_pages(world.sends()[-1].reply_markup) == {"onboarding"}
    async with world.session_factory() as session:
        profile = await session.get(UserProfile, uid)
        assert (profile.onboarding_step, profile.awaiting_input, profile.goal_long, profile.goal_short) == (
            "goal_short", "goal_short", "Спать лучше", None,
        )
        assert profile.onboarding_completed_at is None and profile.reminders_enabled


async def test_access_check_link_opens_onboarding_after_admin_grant(world, tmp_path, monkeypatch):
    await world.command("/start")
    [[button]] = world.sends()[-1].reply_markup.inline_keyboard
    assert button.text == "Проверить доступ"
    [page] = parse_qs(urlsplit(button.web_app.url).query)["page"]
    assert page == "onboarding"
    async with world.session_factory() as session:
        uid = await session.scalar(select(TelegramUser.id).where(TelegramUser.telegram_id == 777))
        assert not (await get_access_status(session, uid, now=world.clock.now())).is_active

    headers = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        params = {"page": page}
        assert (await client.get(HABITS, headers=headers, params=params)).status_code == 403
        async with world.session_factory.begin() as session:
            await renew_access(session, uid, now=world.clock.now())
        response = await client.get(HABITS, headers=headers, params=params)
        assert response.status_code == 200 and response.json()["page"] == "onboarding"
    await world.command("/app")
    [[button]] = world.sends()[-1].reply_markup.inline_keyboard
    assert button.text == "Начать в приложении"


async def test_expired_onboarding_shows_status_with_access_check(world):
    uid = await create_user(world, onboarded=False, levels={}, access_days=1)
    async with world.session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        profile.onboarding_step = "goal_short"
        profile.awaiting_input = "goal_short"
    world.clock.advance(days=2)
    for command in ("/start", "/app", "/checklist", "/help"):
        await world.command(command)
        message = world.sends()[-1]
        assert "Доступ на паузе" in message.text and "@natrium_test" in message.text
        [[button]] = message.reply_markup.inline_keyboard
        assert button.text == "Проверить доступ" and app_pages(message.reply_markup) == {"onboarding"}
    await world.press("ob:skip")
    message = world.sends()[-1]
    assert "Доступ на паузе" in message.text and "@natrium_test" in message.text
    [[button]] = message.reply_markup.inline_keyboard
    assert button.text == "Проверить доступ" and app_pages(message.reply_markup) == {"onboarding"}
    async with world.session_factory() as session:
        assert (await session.get(UserProfile, uid)).onboarding_step == "goal_short"


async def test_main_menu_and_commands_open_web_app(world):
    await create_user(world)
    await world.command("/start")
    message = world.sends()[-1]
    assert "/checklist" in message.text and "Натриум" in message.text
    assert "из 28" not in message.text
    menu = message.reply_markup
    assert app_pages(menu) == set()
    assert [b.text for row in menu.keyboard for b in row] == [kb.BTN_CHECKLIST, kb.BTN_CHALLENGES, kb.BTN_DIARY, kb.BTN_APP]
    await world.dp.feed_update(world.bot, text_update(kb.BTN_APP, tg_user()))
    assert app_pages(world.sends()[-1].reply_markup) == {"home"}
    for command, page in (
        ("app", "home"), ("help", "home"), ("tasks", "tasks"), ("settings", "settings"), ("stats", "stats"),
        ("path", "path"), ("achievements", "achievements"), ("library", "library"),
    ):
        await world.command(f"/{command}")
        assert app_pages(world.sends()[-1].reply_markup) == {page}


@pytest.mark.parametrize(("callback", "page"), [
    ("mt:prep_done:1", "tasks"), ("ss:cal:2026-12", "stats"), ("ss:basis:path", "path"),
    ("lib:i:2", "library"), ("st:rem", "settings"), ("pc:1", "tasks"),
    ("as:1:f:3", "tasks"), ("diary:report:abc", "home"), ("how:6", "home"),
])
async def test_old_callback_opens_corresponding_page(world, callback, page):
    uid = await create_user(world)
    await world.press(callback)
    assert app_pages(world.sends()[-1].reply_markup) == {page}
    assert world.rec.sent(AnswerCallbackQuery)
    async with world.session_factory() as session:
        assert (await session.get(UserProfile, uid)).reminders_enabled


async def test_old_settings_reply_preserves_profile_and_food_input_is_ignored(world):
    uid = await create_user(world)
    old_draft = {"phase": "input", "token": "a" * 32}
    async with world.session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        profile.awaiting_input = "settings:goal_short"
        session.add(DiaryDraft(user_id=uid, data=old_draft))

    await world.dp.feed_update(world.bot, text_update("Моя цель", tg_user()))
    assert app_pages(world.sends()[-1].reply_markup) == {"settings"}
    async with world.session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        assert profile.goal_short is None
        profile.awaiting_input = None

    world.rec.calls.clear()
    await world.dp.feed_update(world.bot, text_update("Бутерброд", tg_user()))
    (hint,) = world.sends()  # старый черновик не продолжается: только общая подсказка
    assert hint.text.startswith("Тут я понимаю") and app_pages(hint.reply_markup) == {"home"}
    async with world.session_factory() as session:
        assert (await session.get(DiaryDraft, uid)).data == old_draft


async def test_old_task_screen_replaced_but_checklist_remains_actionable(world):
    world.clock.set(msk(2026, 12, 1, 7))
    uid = await create_user(world, start_date=date(2026, 11, 30), levels={"nutrition.vegetables": {}})
    await world.tick(msk(2026, 12, 1, 8, 30))
    (checklist,) = await world.checklists(uid)
    await world.tick(msk(2026, 12, 1, 10, 30))
    assert any(
        b.callback_data == f"cl:open:{checklist.id}"
        for message in world.sends() if isinstance(message.reply_markup, InlineKeyboardMarkup)
        for row in message.reply_markup.inline_keyboard for b in row
    )
    (line,) = await world.lines(checklist.id)
    legacy = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Обновить", callback_data=kb.CB_TASKS_HOME),
    ]])
    await world.press(f"cl:{line.id}:d", markup=legacy)
    assert app_pages(world.sends()[-1].reply_markup) == {"tasks"}
    assert (await world.lines(checklist.id))[0].answer is None
    await world.press(f"cl:{line.id}:d", message_id=checklist.message_id)
    assert (await world.lines(checklist.id))[0].answer is not None
    assert (await world.checklists(uid))[0].summary_state == "sent"
