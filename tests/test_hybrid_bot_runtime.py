from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from natrium.bot.outbox_sender import flush_user_outbox
from natrium.models import BotOutbox
from natrium.runtime_health import Heartbeat, main
from natrium.services.progression_outbox import enqueue_message
from tests.factories import create_user
from tests.test_hybrid_bot import app_pages


def test_health_requires_only_checklists(tmp_path, capsys):
    heartbeat = Heartbeat(tmp_path)
    heartbeat.write("checklists", "ok")
    heartbeat.write("nutrition_reports", "error")

    assert main(["--directory", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "checklists ok\n"


async def test_scheduler_and_immediate_outbox_only_send_habits(world):
    uid = await create_user(world, levels={})
    now = world.clock.now()
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Настроить новое задание", callback_data="pc:42")],
        [InlineKeyboardButton(text="Оставить", callback_data="po:43:keep")],
    ])
    async with world.session_factory.begin() as session:
        report = await enqueue_message(
            session, user_id=uid, kind="nutrition_report", ref_key="legacy:report", body="Отчёт", not_before=now,
        )
        content = await enqueue_message(
            session, user_id=uid, kind="content", ref_key="legacy:content", body="Библиотека", not_before=now,
        )
        await enqueue_message(
            session, user_id=uid, kind="checkpoint", ref_key="check:42", body="Задание",
            not_before=now, reply_markup=markup,
        )
    await world.tick()
    assert [m.text for m in world.sends()] == ["Задание"]
    sent = world.sends()[0].reply_markup
    assert app_pages(sent) == {"tasks"}
    assert sent.inline_keyboard[0][0].callback_data is None
    assert sent.inline_keyboard[1][0].callback_data == "po:43:keep"
    await flush_user_outbox(
        world.bot, world.session_factory, world.clock, uid, settings=world.settings, habits_only=True,
    )
    assert [m.text for m in world.sends()] == ["Задание"]
    async with world.session_factory() as session:
        for row_id in (report, content):
            assert (await session.get(BotOutbox, row_id)).state == "pending"
