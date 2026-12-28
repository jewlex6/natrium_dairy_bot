"""Бот не молчит: общая подсказка на то, что никто не разобрал (этап 21.5)."""

import pytest
from aiogram.methods import SendMessage
from aiogram.types import (
    Animation, Audio, Contact, Dice, Document, Location, MessageAutoDeleteTimerChanged, PhotoSize, Poll, PollOption,
    Sticker, Story, Chat, Venue, Video, VideoNote, Voice, WebAppData, WriteAccessAllowed,
)

from natrium.models import Trainer, UserProfile
from tests.factories import create_user, msk
from tests.test_food_journal import DIARY, feed, message_update, say

FALLBACK = "Тут я понимаю кнопки, команды и фото еды. Остальное — в приложении «Натриум»."
FILE = {"file_id": "f", "file_unique_id": "f"}
CONTENT = {
    "text": {"text": "привет"},
    "unknown_command": {"text": "/pogoda"},
    "sticker": {"sticker": Sticker(**FILE, type="regular", width=1, height=1, is_animated=False, is_video=False)},
    "voice": {"voice": Voice(**FILE, duration=1)},
    "video": {"video": Video(**FILE, width=1, height=1, duration=1)},
    "video_note": {"video_note": VideoNote(**FILE, length=1, duration=1)},
    "audio": {"audio": Audio(**FILE, duration=1)},
    "document": {"document": Document(**FILE, mime_type="application/pdf")},
    "image_file": {"document": Document(**FILE, mime_type="image/png")},
    "animation": {"animation": Animation(**FILE, width=1, height=1, duration=1)},
    "contact": {"contact": Contact(phone_number="0", first_name="А")},
    "location": {"location": Location(latitude=0, longitude=0)},
    "venue": {"venue": Venue(location=Location(latitude=0, longitude=0), title="т", address="а")},
    "poll": {"poll": Poll(
        id="1", question="?", options=[PollOption(persistent_id="a", text="а", voter_count=0)], total_voter_count=0,
        is_closed=False, is_anonymous=True, type="regular", allows_multiple_answers=False, allows_revoting=False,
        members_only=False)},
    "dice": {"dice": Dice(emoji="🎲", value=1)},
    "story": {"story": Story(chat=Chat(id=1, type="private"), id=1)},
}
SERVICE = {
    "auto_delete": {"message_auto_delete_timer_changed": MessageAutoDeleteTimerChanged(message_auto_delete_time=60)},
    "write_access": {"write_access_allowed": WriteAccessAllowed()},
    "web_app_data": {"web_app_data": WebAppData(data="x", button_text="y")},
}


@pytest.fixture
async def student(world):
    world.clock.set(msk(2026, 12, 1, 12, 0))
    return await create_user(world, levels={"nutrition.vegetables": {}})


def sent(world):
    return world.rec.sent(SendMessage)


@pytest.mark.parametrize("name", CONTENT)
async def test_student_gets_hint_with_app_button(world, student, name):
    await feed(world, message_update(world, **CONTENT[name]))
    (reply,) = sent(world)
    assert reply.text == FALLBACK
    assert reply.reply_markup.inline_keyboard[0][0].web_app.url.endswith("page=home")


@pytest.mark.parametrize("name", SERVICE)
async def test_service_message_is_ignored(world, student, name):
    await feed(world, message_update(world, **SERVICE[name]))
    assert not world.rec.calls


async def test_edited_message_is_ignored(world, student):
    await feed(world, message_update(world, edited=True, text="правка"))
    assert not world.rec.calls


@pytest.mark.parametrize("field", ["video", "document", "image_file"])
async def test_album_is_answered_once(world, student, field):
    await feed(world, *(message_update(world, media_group_id="a1", **CONTENT[field]) for _ in range(3)))
    assert len(sent(world)) == 1
    await feed(world, message_update(world, media_group_id="a2", **CONTENT[field]))
    assert len(sent(world)) == 2


async def test_user_without_access_sees_access_state(world):
    await say(world, "привет")
    (reply,) = sent(world)
    assert reply.text != FALLBACK and reply.reply_markup.inline_keyboard[0][0].text == "Проверить доступ"


async def test_unfinished_setup_is_offered_to_continue(world):
    world.clock.set(msk(2026, 12, 1, 12, 0))
    await create_user(world, levels={}, onboarded=False)
    await feed(world, message_update(world, **CONTENT["sticker"]))
    (reply,) = sent(world)
    assert "Настрой программу" in reply.text


async def test_text_when_input_is_not_awaited_here_gets_hint(world, student):
    async with world.session_factory.begin() as s:
        (await s.get(UserProfile, student)).awaiting_input = "something:else"
    await say(world, "привет")
    assert [m.text for m in sent(world)] == [FALLBACK]


async def test_awaited_input_and_menu_button_are_not_answered_twice(world, student):
    async with world.session_factory.begin() as s:
        (await s.get(UserProfile, student)).awaiting_input = "settings:timezone"
    await say(world, "Москва")
    await say(world, "⚙️ Настройки")
    assert len(sent(world)) == 2 and all("Открой приложение" in m.text for m in sent(world))


async def test_image_file_with_open_diary_keeps_its_hint(world):
    world.clock.set(msk(2026, 12, 1, 12, 0))
    await create_user(world, levels=DIARY)
    await feed(world, *(message_update(world, media_group_id="g", **CONTENT["image_file"]) for _ in range(3)))
    (reply,) = sent(world)
    assert "как фото" in reply.text


async def test_photo_caption_is_not_answered_by_hint(world):
    world.clock.set(msk(2026, 12, 1, 12, 0))
    await create_user(world, levels=DIARY)
    await feed(world, message_update(world, photo=[PhotoSize(**FILE, width=2, height=2)]))
    await say(world, "Плов")
    assert FALLBACK not in [m.text for m in sent(world)]


async def test_trainer_without_access_gets_one_screen_for_album(world):
    async with world.session_factory.begin() as s:
        s.add(Trainer(username="anya_test", telegram_id=777))
    await feed(world, *(message_update(world, media_group_id="a", **CONTENT["video"]) for _ in range(3)))
    assert len(sent(world)) == 1 and "тренер" in sent(world)[0].text
