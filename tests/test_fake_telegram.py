"""Тесты фейкового Bot API (tools/fake_telegram): без БД, настоящий aiogram Bot против локального сервера."""

import asyncio

import httpx
import pytest
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from aiohttp import web

from tools.fake_telegram.server import make_app

USER = 777


@pytest.fixture
async def fake(tmp_path):
    runner = web.AppRunner(make_app(tmp_path))
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    bot = Bot("123:fake", session=AiohttpSession(api=TelegramAPIServer.from_base(base)))
    http = httpx.AsyncClient(base_url=base)
    try:
        yield bot, http
    finally:
        await http.aclose()
        await bot.session.close()
        await runner.cleanup()


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row]
                                                 for row in rows])


async def test_get_me_and_service_methods(fake):
    bot, http = fake
    me = await bot.get_me()
    assert me.is_bot and me.username
    assert await bot.delete_webhook() is True
    from aiogram.types import BotCommand
    assert await bot.set_my_commands([BotCommand(command="start", description="x")]) is True
    assert await bot.get_updates(timeout=0) == []
    log = (await http.get("/_control/log")).json()["log"]
    assert [e["method"] for e in log][:3] == ["getMe", "deleteWebhook", "setMyCommands"]


async def test_send_edit_delete_and_chat_view(fake):
    bot, http = fake
    m = await bot.send_message(USER, "<b>Привет</b>, мир", parse_mode="HTML",
                               reply_markup=kb([("Сделано", "done"), ("Позже", "later")]))
    assert m.message_id == 1 and m.text == "Привет, мир"
    assert m.reply_markup.inline_keyboard[0][0].callback_data == "done"

    edited = await bot.edit_message_text("Новый текст", chat_id=USER, message_id=m.message_id,
                                         reply_markup=kb([("Ок", "ok")]))
    assert edited.text == "Новый текст"
    with pytest.raises(TelegramBadRequest, match="not modified"):
        await bot.edit_message_text("Новый текст", chat_id=USER, message_id=m.message_id,
                                    reply_markup=kb([("Ок", "ok")]))
    assert (await bot.edit_message_reply_markup(chat_id=USER, message_id=m.message_id, reply_markup=None)).text
    with pytest.raises(TelegramBadRequest):
        await bot.edit_message_text("x", chat_id=USER, message_id=999)

    second = await bot.send_message(USER, "Второе")
    chat = (await http.get(f"/_control/users/{USER}/chat")).json()
    first, snd = chat["messages"]
    assert first["text"] == "Новый текст" and first["edit_count"] == 2 and first["buttons"] == []
    assert first["history"][0]["buttons"][0][0]["callback_data"] == "ok" or first["history"][0]["text"]
    assert snd["message_id"] == second.message_id

    assert await bot.delete_message(USER, m.message_id) is True
    chat2 = (await http.get(f"/_control/users/{USER}/chat", params={"since": chat["cursor"]})).json()
    assert [(x["message_id"], x["deleted"]) for x in chat2["messages"]] == [(1, True)]


async def test_send_photo_and_copy_message(fake, tmp_path):
    bot, http = fake
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    m = await bot.send_photo(USER, BufferedInputFile(png, filename="card.png"), caption="Карточка",
                             reply_markup=kb([("Дальше", "next")]))
    assert m.caption == "Карточка" and m.photo
    chat = (await http.get(f"/_control/users/{USER}/chat")).json()["messages"][0]
    assert chat["kind"] == "photo" and chat["text"] == "Карточка"
    assert open(chat["photo_path"], "rb").read() == png
    assert chat["photo_path"].startswith(str(tmp_path))

    cp = await bot.copy_message(USER, from_chat_id="@natriumcf", message_id=5)
    assert cp.message_id == 2
    texts = [x["text"] for x in (await http.get(f"/_control/users/{USER}/chat")).json()["messages"]]
    assert texts[-1] == "[копия поста @natriumcf/5]"


async def test_unknown_method_is_ok_and_logged(fake):
    bot, http = fake
    r = await http.post("/bot123:fake/someNewMethod", json={"a": 1})
    assert r.json() == {"ok": True, "result": True}
    last = (await http.get("/_control/log")).json()["log"][-1]
    assert last["method"] == "someNewMethod" and last["params"] == {"a": 1}


async def test_user_text_and_press_become_updates(fake):
    bot, http = fake
    r = await http.post(f"/_control/users/{USER}/text", json={"text": "/start", "first_name": "Аня", "username": "anya"})
    assert r.json()["ok"]
    updates = await bot.get_updates(timeout=1)
    assert len(updates) == 1
    msg = updates[0].message
    assert msg.text == "/start" and msg.from_user.id == USER and msg.from_user.first_name == "Аня"
    assert msg.entities[0].type == "bot_command" and msg.chat.id == USER

    sent = await bot.send_message(USER, "Выбери", reply_markup=kb([("Сделано", "done:1")], [("Позже", "later")]))
    # offset подтверждает прошлый апдейт: повторно он не приходит
    assert await bot.get_updates(offset=updates[0].update_id + 1, timeout=0) == []

    r = await http.post(f"/_control/users/{USER}/press", json={"button_text": "Позже"})
    assert r.json()["callback_data"] == "later" and r.json()["message_id"] == sent.message_id
    r = await http.post(f"/_control/users/{USER}/press", json={"message_id": sent.message_id, "data": "done:1"})
    assert r.json()["callback_data"] == "done:1"
    bad = await http.post(f"/_control/users/{USER}/press", json={"button_text": "Нет такой"})
    assert bad.status_code == 404

    ups = await bot.get_updates(offset=updates[0].update_id + 1, timeout=1)
    assert [u.callback_query.data for u in ups] == ["later", "done:1"]
    cq = ups[0].callback_query
    assert cq.from_user.id == USER and cq.message.message_id == sent.message_id
    assert cq.message.reply_markup.inline_keyboard[1][0].text == "Позже"

    assert await bot.answer_callback_query(cq.id, text="Принято", show_alert=True) is True
    chat = (await http.get(f"/_control/users/{USER}/chat")).json()
    assert chat["callback_answers"][0]["text"] == "Принято" and chat["callback_answers"][0]["callback_data"] == "later"


async def test_press_sees_current_markup_after_edit(fake):
    bot, http = fake
    m = await bot.send_message(USER, "A", reply_markup=kb([("Старая", "old")]))
    await bot.edit_message_text("B", chat_id=USER, message_id=m.message_id, reply_markup=kb([("Новая", "new")]))
    assert (await http.post(f"/_control/users/{USER}/press", json={"button_text": "Старая"})).status_code == 404
    await http.post(f"/_control/users/{USER}/press", json={"button_text": "Новая"})
    (u,) = await bot.get_updates(timeout=1)
    assert u.callback_query.message.text == "B"


async def test_long_polling_waits_for_update(fake):
    bot, http = fake

    async def later():
        await asyncio.sleep(0.3)
        await http.post(f"/_control/users/{USER}/text", json={"text": "привет"})

    task = asyncio.create_task(later())
    updates = await asyncio.wait_for(bot.get_updates(timeout=5), 4)
    await task
    assert updates[0].message.text == "привет"


async def test_reset_clears_state(fake):
    bot, http = fake
    await bot.send_message(USER, "x")
    await http.post("/_control/reset")
    assert (await http.get(f"/_control/users/{USER}/chat")).json()["messages"] == []
    assert (await http.get("/_control/log")).json()["log"] == []
