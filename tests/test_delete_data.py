import asyncio
from uuid import uuid4

from aiogram.methods import AnswerCallbackQuery, EditMessageText
from sqlalchemy import select

from natrium.models import (
    AccessPeriod,
    Assignment,
    BotOutbox,
    ContentItem,
    ContentProgress,
    DemoState,
    DiaryAnalysisUsage,
    DiaryDraft,
    DiaryEntry,
    DiaryEntryItem,
    DiaryGoals,
    NutritionGoalVersion,
    NutritionProfile,
    Survey,
    SurveyAnswer,
    TelegramUser,
    UserEvent,
    UserProfile,
)
from natrium.services.diary import EntryWrite, save_entry
from natrium.services.timezone_detect import SETTINGS_PICKER
from tests.factories import create_user, db_all
from tests.telegram import callback_update, command_update, tg_user
from tests.factories import HABITS, authorization, field, habit_client, open_page
from tests.factories import FOOD, GOALS, PROFILE


def _buttons(world):
    keyboard = world.sends()[-1].reply_markup.inline_keyboard
    cancel, confirm = keyboard[0]
    assert (cancel.text, confirm.text) == ("Отмена", "Удалить мои данные")
    return cancel.callback_data, confirm.callback_data


async def _populate(world, user_id, telegram_id):
    now = world.clock.now()
    async with world.session_factory.begin() as session:
        profile = await session.get(UserProfile, user_id)
        profile.goal_long = "Личная цель"
        profile.goal_short = "Ближайшая цель"
        profile.awaiting_input = SETTINGS_PICKER
        profile.timezone_request = "x" * 32
        profile.prompt_message_id = 123
        survey = Survey(user_id=user_id, stage=1)
        session.add(survey)
        await session.flush()
        await save_entry(session, user_id, EntryWrite(
            id=str(uuid4()), date=now.date().isoformat(), meal="Завтрак", **FOOD,
        ))
        session.add_all([
            SurveyAnswer(survey_id=survey.id, user_id=user_id, question_key="goal", answer="test", answered_at=now),
            DiaryGoals(user_id=user_id, data=GOALS),
            NutritionProfile(user_id=user_id, version=1, data=PROFILE),
            NutritionGoalVersion(
                user_id=user_id, version=1, effective_date=now.date(), source="manual", data=GOALS,
            ),
            DiaryDraft(user_id=user_id, data={"text": "черновик"}),
            DiaryAnalysisUsage(user_id=user_id, day=now.date(), count=3),
            DemoState(user_id=user_id, scenario="test", next_day_requested_at=now),
            BotOutbox(user_id=user_id, chat_id=telegram_id, kind="test", ref_key=f"test:{user_id}",
                      body="Текст", not_before=now),
            ContentProgress(
                user_id=user_id, studied_at=now,
                content_item_id=await session.scalar(select(ContentItem.id).where(ContentItem.status == "ready").limit(1)),
            ),
        ])


async def test_delete_data_resets_only_owner_and_keeps_access_and_ai_limit(world):
    owner = await create_user(world, tz="Pacific/Honolulu")
    other = await create_user(world, telegram_id=778)
    await _populate(world, owner, 777)
    await _populate(world, other, 778)
    access_before = (await db_all(world, AccessPeriod, AccessPeriod.user_id == owner))[0]

    await world.command("/delete_data")
    warning = world.sends()[-1].text
    for fragment in ("безвозвратно", "настройки профиля", "история привычек", "цели", "баллы",
                     "дневника", "Telegram ID", "оплаченный доступ", "защиты от злоупотреблений", "История чата"):
        assert fragment in warning
    _, confirm = _buttons(world)
    await world.press(confirm, telegram_id=778)
    assert world.rec.sent(AnswerCallbackQuery)[-1].show_alert
    assert (await db_all(world, UserProfile, UserProfile.user_id == owner))[0].goal_long == "Личная цель"
    await asyncio.gather(world.press(confirm), world.press(confirm))
    assert "Данные удалены" in world.rec.sent(EditMessageText)[-1].text
    assert len(world.rec.sent(EditMessageText)) == 1

    async with world.session_factory() as session:
        for model in (Assignment, BotOutbox, ContentProgress, DemoState, DiaryDraft, DiaryEntry, DiaryEntryItem, DiaryGoals, NutritionProfile,
                      NutritionGoalVersion, Survey, SurveyAnswer, UserEvent):
            assert not (await session.scalars(select(model).where(model.user_id == owner))).all()
            assert (await session.scalars(select(model).where(model.user_id == other))).all()
        profile = await session.get(UserProfile, owner)
        assert profile.timezone == world.settings.default_timezone
        assert profile.diary_sessions_revoked_at == world.clock.now()
        assert profile.onboarding_step is profile.onboarding_completed_at is profile.program_start_date is None
        assert profile.goal_long is profile.goal_short is profile.awaiting_input is profile.timezone_request is None
        assert profile.prompt_message_id is profile.delete_data_token is profile.delete_data_expires_at is None
        other_profile = await session.get(UserProfile, other)
        assert other_profile.goal_long == "Личная цель"
        assert other_profile.diary_sessions_revoked_at is None
        user = await session.get(TelegramUser, owner)
        assert user.telegram_id == 777
        assert user.username is user.first_name is user.last_name is None
        access = await session.get(AccessPeriod, access_before.id)
        assert all(getattr(access, c.key) == getattr(access_before, c.key) for c in AccessPeriod.__table__.columns)
        assert (await session.get(DiaryAnalysisUsage, (owner, world.clock.now().date()))).count == 3

    await world.press(confirm)
    assert world.rec.sent(AnswerCallbackQuery)[-1].show_alert
    assert (await db_all(world, TelegramUser, TelegramUser.id == owner))[0].first_name is None
    await world.command("/start")
    assert "Настрой программу в приложении" in world.sends()[-1].text
    assert world.sends()[-1].reply_markup.inline_keyboard[0][0].text == "Начать в приложении"
    await world.press(confirm)
    assert world.rec.sent(AnswerCallbackQuery)[-1].show_alert
    assert len(world.rec.sent(EditMessageText)) == 1
    assert (await db_all(world, UserProfile, UserProfile.user_id == owner))[0].diary_sessions_revoked_at == world.clock.now()


async def test_delete_data_cancel_preserves_registration_without_access(world):
    uid = await create_user(world, levels={}, access_days=None, onboarded=False)
    async with world.session_factory.begin() as session:
        profile = await session.get(UserProfile, uid)
        profile.onboarding_step = "timezone"
        profile.awaiting_input = "timezone"
        profile.timezone_request = "x" * 32
        profile.prompt_message_id = 500
    await world.command("/delete_data")
    cancel, confirm = _buttons(world)
    await world.press(cancel)
    assert world.rec.sent(EditMessageText)[-1].text == "Удаление отменено."
    await world.press(confirm)
    assert world.rec.sent(AnswerCallbackQuery)[-1].show_alert
    profile = (await db_all(world, UserProfile, UserProfile.user_id == uid))[0]
    assert (profile.onboarding_step, profile.awaiting_input, profile.timezone_request, profile.prompt_message_id) == (
        "timezone", "timezone", "x" * 32, 500,
    )
    assert profile.delete_data_token is profile.delete_data_expires_at is profile.diary_sessions_revoked_at is None
    await world.command("/delete_data")
    await world.press(_buttons(world)[1])
    assert "Данные удалены" in world.rec.sent(EditMessageText)[-1].text


async def test_delete_data_rejects_group_replaced_and_expired_confirmations(world):
    user = tg_user()
    group_command = command_update("/delete_data", user)
    group = group_command.message.chat.model_copy(update={"id": -777, "type": "group"})
    group_command = group_command.model_copy(update={"message": group_command.message.model_copy(update={"chat": group})})
    await world.dp.feed_update(world.bot, group_command)
    assert not world.sends()
    assert not await db_all(world, TelegramUser)

    await world.command("/delete_data")
    _, old_confirm = _buttons(world)
    await world.command("/delete_data")
    _, confirm = _buttons(world)
    assert confirm != old_confirm
    await world.press(old_confirm)
    assert world.rec.sent(AnswerCallbackQuery)[-1].show_alert

    group_callback = callback_update(confirm, user)
    callback = group_callback.callback_query
    callback = callback.model_copy(update={"message": callback.message.model_copy(update={"chat": group})})
    group_callback = group_callback.model_copy(update={"callback_query": callback})
    before = len(world.rec.sent(AnswerCallbackQuery))
    await world.dp.feed_update(world.bot, group_callback)
    assert len(world.rec.sent(AnswerCallbackQuery)) == before
    profile = (await db_all(world, UserProfile))[0]
    assert profile.delete_data_token == confirm.rsplit(":", 1)[1]

    world.clock.advance(minutes=5)
    await world.press(confirm)
    assert world.rec.sent(AnswerCallbackQuery)[-1].show_alert
    assert not world.rec.sent(EditMessageText)
    assert (await db_all(world, UserProfile))[0].diary_sessions_revoked_at is None


async def test_old_mini_app_cannot_restore_deleted_data(world, tmp_path, monkeypatch):
    user_id = await create_user(world, levels={})
    await _populate(world, user_id, 777)
    old_auth = authorization(777, world.clock.now())
    async with habit_client(world, tmp_path, monkeypatch) as client:
        settings = await open_page(client, old_auth, "settings", "morning_yesterday")
        edit = {"action": field(settings)["action"], "value": "07:30"}
        await world.command("/delete_data")
        await world.press(_buttons(world)[1])
        await world.command("/start")
        assert (await client.get(HABITS, headers=old_auth)).status_code == 401
        assert (await client.post(HABITS, json=edit, headers=old_auth)).status_code == 401

        world.clock.advance(seconds=1)
        fresh_auth = authorization(777, world.clock.now())
        response = await open_page(client, fresh_auth, "home")
        assert response["page"] == "onboarding"
        assert field(response)["type"] == "timezone"
        assert "Личная цель" not in str(response)
        assert (await client.post(HABITS, json=edit, headers=fresh_auth)).status_code == 409
        assert not await db_all(world, DiaryEntry, DiaryEntry.user_id == user_id)
