from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

from natrium.models import DiaryAnalysisUsage, DiaryDraft
from natrium.services import diary_ai
from tests.factories import create_user, db_all
from tests.telegram import command_update, text_update, tg_user


async def test_legacy_diary_ui_opens_habits_and_food_input_has_no_effect(world, monkeypatch):
    await create_user(world, levels={})
    provider = AsyncMock()
    monkeypatch.setattr(diary_ai, "analyze", provider)
    await world.command("/diary")
    await world.press("diary:edit")
    assert len(world.sends()) == 2
    locked, legacy = world.sends()
    assert "Дневник питания пока закрыт" in locked.text  # /diary — новый дневник, а не переход в приложение
    button = legacy.reply_markup.inline_keyboard[0][0]
    assert parse_qs(urlsplit(button.web_app.url).query)["page"] == ["home"]
    await world.dp.feed_update(world.bot, text_update("Овсянка 120 г", tg_user()))
    [_, _, hint] = world.sends()  # текст не попадает в дневник: общая подсказка
    assert "понимаю кнопки" in hint.text
    provider.assert_not_awaited()
    assert not await db_all(world, DiaryDraft)
    assert not await db_all(world, DiaryAnalysisUsage)


async def test_group_command_does_not_expose_mini_app(world):
    update = command_update("/diary", tg_user())
    chat = update.message.chat.model_copy(update={"type": "group", "id": -777})
    message = update.message.model_copy(update={"chat": chat})
    await world.dp.feed_update(world.bot, update.model_copy(update={"message": message}))
    assert not world.sends()
